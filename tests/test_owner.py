import uuid
from concurrent.futures import ThreadPoolExecutor

from app.dates import add_months, month_start, period_of, today
from app.services import run_billing

from .conftest import new_owner


def member(api, fee=1000, **extra):
    body = {"name": "Test Member", "phone": "9000000001", "monthlyFee": fee, **extra}
    return api("POST", api.b + "/members", 201, body)


def pay(api, mid, amount, want=201, key=None, **extra):
    body = {"amount": amount, "method": "upi", "idempotencyKey": key or uuid.uuid4().hex, **extra}
    return api("POST", f"/members/{mid}/payments", want, body)


def test_sample_business_is_usable_and_clears(alice):
    b = alice.business
    assert b["hasSampleData"] and b["memberCount"] == 6 and b["groupCount"] == 2
    d = alice("GET", alice.b + "/dashboard")
    due = alice("GET", alice.b + "/members", status="due")
    paid = alice("GET", alice.b + "/members", status="paid")
    assert due["total"] + paid["total"] == 6 and due["total"] == d["dueMemberCount"]
    assert sum(m["outstanding"] for m in due["items"]) == d["outstanding"]
    assert d["profit"] == d["collected"] - d["expenses"]
    assert d["expenses"] == alice("GET", alice.b + "/expenses")["sum"]
    payments = alice("GET", alice.b + "/payments", limit=200)
    assert sum(p["amount"] for p in payments["items"]) == d["collected"]
    assert alice("GET", alice.b + "/members", q="rahul")["total"] == 1

    # real rows next to sample rows survive the clear
    group = alice("GET", alice.b + "/groups")["items"][0]
    real = member(alice, groupId=group["id"])
    alice("POST", alice.b + "/expenses", 201, {"spentOn": "Real", "amount": 70, "date": str(today())})
    pay(alice, due["items"][0]["id"], 10)
    assert alice("DELETE", alice.b + "/sample-data")["deleted"] > 20
    left = alice("GET", alice.b + "/members")
    assert [m["id"] for m in left["items"]] == [real["id"]] and left["items"][0]["groupId"] is None
    assert alice("GET", alice.b + "/expenses")["sum"] == 70
    d = alice("GET", alice.b + "/dashboard")
    assert (d["collected"], d["outstanding"], d["groupCount"], d["profit"]) == (0, 1000, 0, -70)
    assert alice("DELETE", alice.b + "/sample-data")["deleted"] == 0


def test_payments(bob, db):
    this = month_start(today())
    m = member(bob, 1000, joinedOn=str(this))
    mid = m["id"]
    assert (m["outstanding"], m["hasDue"], m["initials"]) == (1000, True, "TM")
    later = add_months(this, 2)
    assert run_billing(db, later) >= 2
    db.commit()
    assert run_billing(db, later) == 0  # twice is harmless
    db.commit()

    first = pay(bob, mid, 1500, key="k1")
    assert first["outstanding"] == 1500
    assert pay(bob, mid, 1500, key="k1") == first  # same key, same payment
    inv = bob("GET", f"/members/{mid}/invoices")["items"]
    assert [(i["period"], i["paidAmount"], i["status"]) for i in inv] == [
        (period_of(add_months(this, 2)), 0, "due"),
        (period_of(add_months(this, 1)), 500, "partial"),
        (period_of(this), 1000, "paid"),
    ]
    assert inv[2]["paidOn"] == str(today()) and inv[1]["paidOn"] is None
    assert pay(bob, mid, 1501, 409) == "overpayment"
    assert pay(bob, mid, 0, 422) == "validation_error"
    assert pay(bob, mid, 1500, note="rest")["outstanding"] == 0
    assert bob("GET", f"/members/{mid}/fee-status")["outstanding"] == 0

    bob("DELETE", f"/payments/{first['payment']['id']}", 204)
    assert bob("DELETE", f"/payments/{first['payment']['id']}", 404) == "not_found"
    inv = bob("GET", f"/members/{mid}/invoices")["items"]
    assert [(i["paidAmount"], i["status"]) for i in inv] == [(1000, "paid"), (500, "partial"), (0, "due")]
    status = bob("GET", f"/members/{mid}/fee-status")
    assert status["outstanding"] == 1500 and status["nextDueOn"] == inv[2]["dueOn"]

    bob("POST", bob.b + "/expenses", 201, {"spentOn": "Rent", "amount": 400, "date": str(this)})
    bob("POST", bob.b + "/expenses", 201, {"spentOn": "Old", "amount": 50, "date": str(add_months(this, -3))})
    d = bob("GET", bob.b + "/dashboard")
    assert (d["collected"], d["outstanding"], d["expenses"], d["profit"]) == (1500, 1500, 450, 1050)
    assert d["dueMemberCount"] == 1
    d = bob("GET", bob.b + "/dashboard", month=period_of(this))
    assert (d["collected"], d["outstanding"], d["expenses"], d["profit"]) == (1500, 1000, 400, 1100)
    assert bob("GET", bob.b + "/dashboard", 422, month="2026-13") == "validation_error"
    assert bob("GET", bob.b + "/expenses", **{"from": str(this)})["sum"] == 400
    assert bob("GET", f"/members/{mid}/statement.pdf")[:5] == b"%PDF-"

    # a changed fee moves this month's unpaid invoice
    assert bob("PATCH", f"/members/{mid}", json={"monthlyFee": 1200})["outstanding"] == 1700


def test_parallel_payments_never_overpay(client, bob):
    mid = member(bob, 1000)["id"]

    def go(i):
        body = {"amount": 700, "method": "cash", "idempotencyKey": f"p{i % 2}"}
        return client.post(f"/v1/members/{mid}/payments", json=body, headers=bob.headers).status_code

    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(go, range(4)))
    assert sorted(codes) == [201, 201, 409, 409]
    assert bob("GET", f"/members/{mid}")["outstanding"] == 300


def test_group_delete_keeps_members_and_reminders(bob):
    g = bob("POST", bob.b + "/groups", 201, {"name": "G", "timing": "6 AM", "monthlyFee": 500})
    m = member(bob, 500, groupId=g["id"])
    assert m["groupName"] == "G"
    bob("DELETE", f"/groups/{g['id']}", 204)
    assert bob("GET", f"/members/{m['id']}")["groupId"] is None
    text = bob("POST", f"/members/{m['id']}/reminders/preview", json={"channel": "whatsapp"})["message"]
    assert "500" in text
    r = bob("POST", f"/members/{m['id']}/reminders", 201, {"channel": "whatsapp", "message": text})
    assert r["link"].startswith("https://wa.me/919000000001?text=")
    r = bob("POST", f"/members/{m['id']}/reminders", 201, {"channel": "sms", "message": "a&b"})
    assert r["link"] == "sms:+919000000001?body=a%26b"
    assert bob("GET", f"/members/{m['id']}/reminders")["total"] == 2
    bob("DELETE", f"/members/{m['id']}", 204)


def test_an_owner_never_sees_another_owners_rows(client, bob):
    eve = new_owner(client, False, "Eve")
    g = bob("POST", bob.b + "/groups", 201, {"name": "Private", "timing": "", "monthlyFee": 500})["id"]
    m = member(bob, 500)["id"]
    p = pay(bob, m, 100)["payment"]["id"]
    e = bob("POST", bob.b + "/expenses", 201, {"spentOn": "Secret", "amount": 5, "date": str(today())})["id"]
    person = {"name": "X", "phone": "9000000002", "monthlyFee": 1}
    mine = member(eve, 10)["id"]
    calls = [
        ("PATCH", bob.b, {"name": "Mine"}),
        ("DELETE", bob.b, None),
        ("DELETE", bob.b + "/sample-data", None),
        ("GET", bob.b + "/dashboard", None),
        ("GET", bob.b + "/groups", None),
        ("POST", bob.b + "/groups", {"name": "X", "timing": "", "monthlyFee": 1}),
        ("PATCH", f"/groups/{g}", {"name": "X"}),
        ("DELETE", f"/groups/{g}", None),
        ("GET", bob.b + "/members", None),
        ("POST", bob.b + "/members", person),
        ("POST", eve.b + "/members", {**person, "groupId": g}),
        ("PATCH", f"/members/{mine}", {"groupId": g}),
        ("GET", f"/members/{m}", None),
        ("PATCH", f"/members/{m}", {"name": "X"}),
        ("DELETE", f"/members/{m}", None),
        ("GET", f"/members/{m}/fee-status", None),
        ("GET", f"/members/{m}/invoices", None),
        ("GET", f"/members/{m}/payments", None),
        ("GET", bob.b + "/payments", None),
        ("POST", f"/members/{m}/payments", {"amount": 1, "method": "cash", "idempotencyKey": "evil"}),
        ("DELETE", f"/payments/{p}", None),
        ("GET", f"/members/{m}/statement.pdf", None),
        ("POST", f"/members/{m}/reminders/preview", {"channel": "sms"}),
        ("POST", f"/members/{m}/reminders", {"channel": "sms", "message": "x"}),
        ("GET", f"/members/{m}/reminders", None),
        ("GET", bob.b + "/expenses", None),
        ("POST", bob.b + "/expenses", {"spentOn": "x", "amount": 1, "date": str(today())}),
        ("PATCH", f"/expenses/{e}", {"amount": 1}),
        ("DELETE", f"/expenses/{e}", None),
        ("GET", "/members/not-a-uuid", None),
    ]
    for method, path, body in calls:
        assert eve(method, path, 404, body) == "not_found"
    assert [b["id"] for b in eve("GET", "/businesses")["items"]] == [eve.business["id"]]
    assert bob("GET", f"/members/{m}")["outstanding"] == 400  # untouched
