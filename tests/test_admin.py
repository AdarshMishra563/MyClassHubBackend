import uuid

import pytest
from sqlalchemy import func, select

from app.models import Admin, AuditLog, Group, Invoice, Member, Payment

from .conftest import ADMIN, ADMIN_PASSWORD, Api, auth, new_owner

EDITS = {
    "users": {"name": "New Name"},
    "businesses": {"category": "Dance"},
    "groups": {"monthlyFee": 999},
    "members": {"name": "Edited Member"},
    "invoices": {"dueOn": "2026-01-07"},
    "payments": {"note": "checked"},
    "expenses": {"amount": 4321},
    "reminders": {"message": "edited"},
}


def login(client, username, password):
    return client.post("/v1/admin/login", json={"username": username, "password": password})


def test_tokens_are_not_interchangeable(client, admin, bob):
    for path in ("/admin/me", "/admin/stats", "/admin/users", "/admin/audit", "/admin/admins"):
        assert bob("GET", path, 401) == "unauthorized"
    assert bob("DELETE", "/admin/sample-data", 401) == "unauthorized"
    assert admin("GET", "/me", 401) == "unauthorized"
    assert admin("GET", "/businesses", 401) == "unauthorized"
    assert client.get("/v1/admin/stats").status_code == 401
    assert client.get("/v1/admin/stats", headers=auth("mca_" + "x" * 40)).status_code == 401


def test_bootstrap_admin_is_hashed(client, db):
    row = db.scalar(select(Admin).where(Admin.username == ADMIN))
    assert row.password_hash.startswith("$argon2id$") and ADMIN_PASSWORD not in row.password_hash


@pytest.mark.parametrize("username", ["locked@example.com", "nobody@example.com"])
def test_lockout(client, admin, username):
    if username.startswith("locked"):
        body = {"email": "Locked@example.com", "temporaryPassword": "correct-horse"}
        assert admin("POST", "/admin/admins", 201, body)["mustChangePassword"] is True
        assert login(client, username, "correct-horse").status_code == 200
    for _ in range(5):
        r = login(client, username, "wrong")
        assert (r.status_code, r.json()["error"]["code"]) == (401, "invalid_credentials")
    r = login(client, username.upper(), "correct-horse")  # right password, still locked, any letter case
    assert (r.status_code, r.json()["error"]["code"]) == (429, "admin_locked")
    assert int(r.headers["retry-after"]) > 800


def test_resources(client, admin, db):
    owner = new_owner(client, True, "Res", email="res@example.com")
    uid, bid = owner.user["id"], owner.business["id"]
    stats = admin("GET", "/admin/stats")
    assert stats["sampleRows"] > 200 and stats["users"] >= 2
    ids = {}
    for name, edit in EDITS.items():
        if name == "reminders":
            owner("POST", f"/members/{ids['members']}/reminders", 201, {"channel": "sms", "message": "hello"})
        parent = ids["members"] if name == "reminders" else uid
        rows = admin("GET", f"/admin/{name}", parentId=parent, sort="-createdAt", limit=200)
        assert rows["total"] >= 1, name
        row = rows["items"][0]
        ids[name] = row["id"]
        if name != "users":
            assert row["ownerName"] == "New Name" and row["createdAt"]
        item = admin("PATCH", f"/admin/{name}/{row['id']}", json=edit)
        key, value = next(iter(edit.items()))
        assert item[key] == value
        assert admin("PATCH", f"/admin/{name}/{row['id']}", 422, {"id": str(uuid.uuid4())}) == "validation_error"
    assert admin("GET", "/admin/users", q="res@example")["items"][0]["isAdmin"] is False
    assert admin("GET", "/admin/groups", 422, sort="passwordHash") == "validation_error"
    assert admin("GET", "/admin/admin_sessions", 404) == "not_found"
    assert admin("GET", f"/admin/members/{uuid.uuid4()}", 404) == "not_found"

    # a payment removed by the admin makes its invoices due again
    detail = admin("GET", f"/admin/users/{uid}")
    assert detail["deletes"]["members"] == 6 and detail["deletes"]["users"] == 1
    before = admin("GET", "/admin/stats")["outstanding"]
    pays = admin("GET", "/admin/payments", parentId=bid, limit=3)["items"]
    assert admin("DELETE", f"/admin/payments/{pays[0]['id']}")["deleted"] == {"payments": 1}
    got = admin("POST", "/admin/payments/bulk-delete", json={"ids": [p["id"] for p in pays]})
    assert got["deleted"] == {"payments": 2}  # the first one is already gone
    assert admin("GET", "/admin/stats")["outstanding"] == before + sum(p["amount"] for p in pays)

    # group: members stay. member: its children go. user: everything goes.
    group = admin("GET", "/admin/groups", parentId=bid)["items"][0]
    assert admin("DELETE", f"/admin/groups/{group['id']}")["deleted"] == {"groups": 1}
    assert db.scalar(select(func.count()).select_from(Member).where(Member.business_id == uuid.UUID(bid))) == 6
    detail = admin("GET", f"/admin/members/{ids['members']}")
    assert admin("DELETE", f"/admin/members/{ids['members']}")["deleted"] == detail["deletes"]
    assert detail["deletes"]["invoices"] >= 1 and detail["deletes"]["reminders"] == 1
    for name in ("invoices", "expenses"):
        row = admin("GET", f"/admin/{name}", parentId=bid)["items"][0]
        assert admin("DELETE", f"/admin/{name}/{row['id']}")["deleted"] == {name: 1}
    detail = admin("GET", f"/admin/businesses/{bid}")
    got = admin("POST", "/admin/businesses/bulk-delete", json={"ids": [bid]})
    assert got["deleted"] == detail["deletes"] and got["deleted"]["members"] == 5
    assert admin("DELETE", f"/admin/users/{uid}")["deleted"] == {"users": 1}
    assert admin("DELETE", f"/admin/users/{uid}", 404) == "not_found"
    db.rollback()
    assert db.scalar(select(func.count()).select_from(Group).where(Group.business_id == uuid.UUID(bid))) == 0
    gone = uuid.UUID(ids["members"])
    assert db.scalar(select(func.count()).select_from(Invoice).where(Invoice.member_id == gone)) == 0

    log = admin("GET", "/admin/audit", limit=200)["items"]
    seen = {(a["action"], a["resource"]) for a in log}
    assert {("update", n) for n in EDITS} <= seen
    assert {("delete", n) for n in ("users", "members", "groups", "payments", "invoices", "expenses")} <= seen
    assert {("bulk-delete", "payments"), ("bulk-delete", "businesses")} <= seen
    assert all(a["admin"] == ADMIN for a in log)


def test_admin_accounts(client, admin, db):
    owner = new_owner(client, False, "Grant", email="Grant@Example.com")
    uid = owner.user["id"]
    got = admin("POST", f"/admin/users/{uid}/grant-admin", 201)
    temp, aid = got["temporaryPassword"], got["id"]
    assert got["username"] == "grant@example.com" and got["mustChangePassword"] and len(temp) >= 16
    assert admin("GET", f"/admin/users/{uid}")["item"]["isAdmin"] is True
    assert admin("POST", f"/admin/users/{uid}/grant-admin", 409) == "already_admin"
    assert admin("POST", "/admin/admins", 409, {"email": "GRANT@example.com"}) == "already_admin"
    demo = admin("GET", "/admin/users", q="Ankit")["items"][0]
    assert demo["clerkId"] is None
    assert admin("POST", f"/admin/users/{demo['id']}/grant-admin", 422) == "no_email"
    weak = {"email": "x@example.com", "temporaryPassword": "short"}
    assert admin("POST", "/admin/admins", 422, weak) == "validation_error"

    r = login(client, "grant@EXAMPLE.com", temp)
    second = Api(client, auth(r.json()["token"]))
    other = Api(client, auth(login(client, "grant@example.com", temp).json()["token"]))
    assert r.json()["admin"]["mustChangePassword"] is True
    for method, path in [("GET", "/admin/stats"), ("GET", "/admin/users"), ("GET", "/admin/audit"), ("GET", "/admin/admins"),
                         ("DELETE", "/admin/sample-data"), ("DELETE", f"/admin/users/{uid}")]:  # fmt: skip
        assert second(method, path, 403) == "must_change_password"
    assert second("GET", "/admin/me")["mustChangePassword"] is True
    second("POST", "/admin/password", 403, {"current": "wrong", "new": "a-new-password"})
    second("POST", "/admin/password", 422, {"current": temp, "new": "short"})
    second("POST", "/admin/password", 204, {"current": temp, "new": "a-new-password"})
    assert second("GET", "/admin/me")["mustChangePassword"] is False
    second("GET", "/admin/stats")
    assert other("GET", "/admin/me", 401) == "unauthorized"  # other sessions ended

    me = admin("GET", "/admin/me")["id"]
    assert admin("DELETE", f"/admin/admins/{me}", 409) == "cannot_change_self"
    assert admin("PATCH", f"/admin/admins/{me}", 409, {"active": False}) == "cannot_change_self"
    assert admin("POST", f"/admin/admins/{me}/reset-password", 409) == "cannot_change_self"

    again = admin("POST", f"/admin/admins/{aid}/reset-password")
    assert again["mustChangePassword"] and second("GET", "/admin/me", 401) == "unauthorized"
    assert login(client, "grant@example.com", "a-new-password").status_code == 401
    second = Api(client, auth(login(client, "grant@example.com", again["temporaryPassword"]).json()["token"]))
    assert admin("PATCH", f"/admin/admins/{aid}", json={"active": False})["active"] is False
    assert second("GET", "/admin/me", 401) == "unauthorized"
    r = login(client, "grant@example.com", again["temporaryPassword"])
    assert r.json()["error"]["code"] == "account_disabled"
    admin("DELETE", f"/admin/admins/{aid}", 204)
    assert admin("GET", "/admin/admins", q="grant@")["total"] == 0
    assert owner("GET", "/me")["id"] == uid  # the owner account stays

    details = " ".join(str(d) for d in db.scalars(select(AuditLog.details)))
    for secret in (temp, again["temporaryPassword"], "a-new-password", "correct-horse"):
        assert secret not in details
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.resource == "admins")))
    assert {"grant", "update", "delete", "reset_password"} <= actions


def test_sample_data_clear_keeps_real_rows(client, admin, db):
    owner = new_owner(client, True, "Keep")
    real = owner("POST", owner.b + "/members", 201, {"name": "Real", "phone": "9000000009", "monthlyFee": 300})
    pay = {"amount": 100, "method": "cash", "idempotencyKey": "real"}
    owner("POST", f"/members/{real['id']}/payments", 201, pay)
    deleted = admin("DELETE", "/admin/sample-data")["deleted"]
    assert deleted["members"] >= 29 and deleted["groups"] >= 8
    assert admin("GET", "/admin/stats")["sampleRows"] == 0
    assert owner("GET", f"/members/{real['id']}")["outstanding"] == 200
    kept = select(func.count()).select_from(Payment).where(Payment.member_id == uuid.UUID(real["id"]))
    assert db.scalar(kept) == 1
    assert owner("GET", "/businesses")["total"] == 1
    for _ in range(2):  # making it again never doubles it
        assert admin("POST", "/admin/sample-data")["created"]["members"] == 23
    assert admin("GET", "/admin/stats")["sampleRows"] == 227


def test_logout(client):
    api = Api(client, auth(login(client, ADMIN, ADMIN_PASSWORD).json()["token"]))
    api("POST", "/admin/logout", 204)
    assert api("GET", "/admin/me", 401) == "unauthorized"
