import base64
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app import clerk
from app.config import Settings, get_settings
from app.errors import AppError

from .conftest import KEY, KID, Api, auth, jwk, new_owner, token

OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def b64(data) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forged_hs256() -> str:
    """Algorithm confusion: HMAC signed with the public key."""
    pem = KEY.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    head = b64({"alg": "HS256", "typ": "JWT", "kid": KID}) + "." + token("user_evil").split(".")[1]
    return head + "." + b64(hmac.new(pem, head.encode(), hashlib.sha256).digest())


def forged_none() -> str:
    return b64({"alg": "none", "kid": KID}) + "." + token("user_evil").split(".")[1] + "."


def tampered() -> str:
    head, _, sig = token("user_x").split(".")
    return f"{head}.{token('user_evil').split('.')[1]}.{sig}"


BAD = {
    "wrong issuer": token(iss="https://evil.example"),
    "issuer prefix": token(iss="https://clerk.test.evil.example"),
    "no issuer": token(drop=("iss",)),
    "expired": token(exp=1_700_000_000),
    "no expiry": token(drop=("exp",)),
    "not yet valid": token(nbf=4_000_000_000),
    "no sub": token(drop=("sub",)),
    "empty sub": token(sub=""),
    "long sub": token(sub="x" * 65),
    "pending session": token(sts="pending"),
    "unknown kid": token(kid="other"),
    "no kid": token(kid=None),
    "other key, same kid": token(key=OTHER),
    "RS512": token(alg="RS512"),
    "HS256 with the public key": forged_hs256(),
    "none": forged_none(),
    "tampered": tampered(),
    "garbage": "not-a-token",
    "admin-like": "mca_abcdef",
}


@pytest.mark.parametrize("name", BAD)
def test_bad_tokens_are_401(client, name):
    r = client.get("/v1/me", headers=auth(BAD[name]))
    assert (r.status_code, r.json()["error"]["code"]) == (401, "unauthorized")


def test_missing_header_is_401(client):
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me", headers={"Authorization": f"Basic {token()}"}).status_code == 401


def test_leeway_and_good_token():
    assert clerk.verify(token("user_ok", exp=int(time.time()) - 10)) == "user_ok"
    with pytest.raises(AppError):
        clerk.verify(token("user_ok", exp=int(time.time()) - 40))


def test_azp_only_when_configured(monkeypatch):
    assert clerk.verify(token("u1", azp="https://evil.example")) == "u1"
    monkeypatch.setattr(get_settings(), "clerk_authorized_parties", "https://good.example")
    assert clerk.verify(token("u1", azp="https://good.example")) == "u1"
    assert clerk.verify(token("u1")) == "u1"  # native apps have no azp
    with pytest.raises(AppError):
        clerk.verify(token("u1", azp="https://evil.example"))


def test_keys_are_fetched_at_most_once_a_minute():
    calls = []
    keys = [{"kty": "oct", "kid": "hmac", "k": "c2VjcmV0", "alg": "HS256"}, jwk()]
    store = clerk.KeyStore(lambda: calls.append(1) or {"keys": keys})
    assert store.get(KID) and store.get("nope") is None and store.get("nope2") is None
    assert store.get("hmac") is None  # only RSA signing keys are kept
    assert len(calls) == 1
    store.tried_at -= 61
    keys.append(jwk(OTHER, "rotated"))
    assert store.get("rotated") and len(calls) == 2


def test_unreachable_clerk_fails_closed(monkeypatch):
    def down():
        raise OSError("down")

    monkeypatch.setattr(clerk, "keystore", clerk.KeyStore(down))
    with pytest.raises(AppError) as e:
        clerk.verify(token())
    assert (e.value.status_code, e.value.code) == (503, "auth_unavailable")


def test_profile_gate_and_complete_once(client):
    api = Api(client, auth(token("user_gate")))
    me = api("GET", "/me")
    assert me["clerkId"] == "user_gate" and me["profileComplete"] is False and me["name"] is None
    assert api("GET", "/me")["id"] == me["id"]
    for method, path, body in [
        ("GET", "/businesses", None),
        ("POST", "/businesses", {"name": "X"}),
        ("GET", f"/members/{me['id']}", None),
    ]:
        assert api(method, path, 403, body) == "profile_incomplete"
    body = {
        "name": " Gita ",
        "phone": "09876543211",
        "email": "gita@example.com",
        "business": {"name": "Gita Dance"},
        "group": {"name": "Kids", "timing": "5 PM", "monthlyFee": 900},
        "withSampleData": False,
    }
    assert api("POST", "/me/complete-profile", 422, {**body, "phone": "123"}) == "validation_error"

    def complete(_):
        return client.post("/v1/me/complete-profile", json=body, headers=api.headers).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(complete, range(2))) == [201, 409]
    assert api("POST", "/me/complete-profile", 409, body) == "already_complete"
    got = api("GET", "/businesses")
    assert got["total"] == 1 and got["items"][0]["groupCount"] == 1 and not got["items"][0]["hasSampleData"]
    assert api("PATCH", "/me", json={"city": "Pune", "name": None})["city"] == "Pune"
    me = api("GET", "/me")
    assert (me["name"], me["phone"], me["profileComplete"]) == ("Gita", "+919876543211", True)


def test_first_call_is_race_safe(client):
    headers = auth(token("user_race"))
    with ThreadPoolExecutor(3) as pool:
        ids = {r.json()["id"] for r in pool.map(lambda _: client.get("/v1/me", headers=headers), range(3))}
    assert len(ids) == 1


def test_disabled_user_and_delete_me(client, admin):
    api = new_owner(client, False, "Dev")
    admin("PATCH", f"/admin/users/{api.user['id']}", json={"active": False})
    assert api("GET", "/me", 403) == "account_disabled"
    assert api("GET", "/businesses", 403) == "account_disabled"
    admin("PATCH", f"/admin/users/{api.user['id']}", json={"active": True})
    api("DELETE", "/me", 204)
    again = api("GET", "/me")
    assert again["id"] != api.user["id"] and again["profileComplete"] is False
    assert admin("GET", f"/admin/businesses/{api.business['id']}", 404) == "not_found"


def test_unsafe_settings_refuse_to_start():
    base = dict(database_url="postgresql://x", clerk_issuer="https://clerk.test", _env_file=None)
    with pytest.raises(ValueError, match="ADMIN_PASSWORD"):
        Settings(**base, app_env="production", admin_password="Short-1")
    Settings(**base, app_env="production", admin_password="long-enough-1")
    with pytest.raises(ValueError):
        Settings(**{**base, "clerk_issuer": "http://clerk.test"})


def test_body_limit_and_headers(client):
    r = client.post("/v1/admin/login", content=b"x" * 70_000)
    assert (r.status_code, r.json()["error"]["code"]) == (413, "too_large")
    r = client.post("/v1/admin/login", content=(b"x" * 10_000 for _ in range(8)))  # chunked, no length
    assert r.status_code == 413
    r = client.post("/v1/admin/login", json={})
    assert r.status_code == 422 and set(r.json()["error"]) == {"code", "message"}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert client.get("/nowhere").json()["error"]["code"] == "not_found"
