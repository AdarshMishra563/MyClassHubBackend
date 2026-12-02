"""Verifies Clerk session tokens offline with Clerk's public keys. No Clerk secret is used."""

import json
import logging
import threading
import time
import urllib.request

import jwt

from .config import get_settings, split
from .errors import AppError, unauthorized

log = logging.getLogger("uvicorn.error")

LEEWAY = 30  # seconds of clock difference we accept
FRESH_FOR = 3600  # refetch the keys hourly, so a removed key stops working
MAX_STALE = 24 * 3600  # keep using known keys this long while Clerk can't be reached
RETRY_AFTER = 60  # at most one fetch per minute, whatever kids we are sent


def fetch_jwks() -> dict:
    url = get_settings().clerk_issuer + "/.well-known/jwks.json"
    req = urllib.request.Request(url, headers={"User-Agent": "jwks-client/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as res:
        return json.loads(res.read(256 * 1024))


class KeyStore:
    """Clerk's public keys by key id. `fetch` is replaceable for tests."""

    def __init__(self, fetch=fetch_jwks):
        self.fetch = fetch
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.keys: dict[str, object] = {}
        self.fetched_at = float("-inf")
        self.tried_at = float("-inf")

    def get(self, kid: str):
        """The key, or None if Clerk doesn't have it. Raises 503 when we can't know (fail closed)."""
        now = time.monotonic()
        if kid not in self.keys or now - self.fetched_at > FRESH_FOR:
            self._refresh(kid)
        if time.monotonic() - self.fetched_at > MAX_STALE:
            raise AppError(503, "auth_unavailable", "Sign-in can't be checked right now. Please try again.")
        return self.keys.get(kid)

    def _refresh(self, kid: str) -> None:
        with self.lock:
            now = time.monotonic()
            if now - self.tried_at < RETRY_AFTER:
                return
            self.tried_at = now
            try:
                keys = {}
                for k in self.fetch().get("keys", []):
                    if k.get("kty") == "RSA" and k.get("use", "sig") == "sig" and k.get("alg", "RS256") == "RS256":
                        keys[k["kid"]] = jwt.PyJWK(k, algorithm="RS256").key
                if not keys:
                    raise ValueError("no usable keys")
                self.keys, self.fetched_at = keys, time.monotonic()
            except Exception as exc:
                log.warning("could not fetch sign-in keys: %s", type(exc).__name__)


keystore = KeyStore()


def verify(token: str) -> str:
    """Returns the Clerk user id, or raises 401."""
    settings = get_settings()
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str):
            raise unauthorized()
        key = keystore.get(kid)
        if key is None:
            raise unauthorized()
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],  # never taken from the token
            issuer=settings.clerk_issuer,
            leeway=LEEWAY,
            options={"require": ["exp", "iss", "sub"], "verify_aud": False},
        )
    except jwt.PyJWTError:
        raise unauthorized() from None
    sub, azp = claims.get("sub"), claims.get("azp")
    if not isinstance(sub, str) or not 1 <= len(sub) <= 64 or "\x00" in sub:
        raise unauthorized()
    if claims.get("sts") == "pending":  # Clerk: signed in, but still has required steps to finish
        raise unauthorized()
    allowed = split(settings.clerk_authorized_parties)
    if allowed and azp and azp not in allowed:  # native apps have no azp
        raise unauthorized()
    return sub
