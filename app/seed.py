"""Sample data: the demo owner (visible to admins) and the starter data of a new owner's first business."""

import datetime as dt
import uuid

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from .dates import add_months, due_date, month_start, period_of, today
from .models import Business, Expense, Group, Invoice, Member, Payment, PaymentAllocation, Reminder, User, utcnow
from .services import clear_sample

DEMO_PHONE = "+919876543210"
DEMO_NAME = "Ankit"
METHODS = ("upi", "cash", "upi", "bank", "card")

# name, timing, fee, then members: (name, months billed, months paid). 2.5 months paid = the third is half paid.
YOGA = [
    ("Morning Yoga", "6:00 AM - 7:00 AM", 1500, [
        ("Rahul Sharma", 5, 5), ("Priya Patel", 5, 4), ("Sneha Iyer", 5, 5), ("Vikram Singh", 5, 3.5),
        ("Kavita Nair", 4, 4), ("Arjun Mehta", 3, 2)]),
    ("Evening Yoga", "6:30 PM - 7:30 PM", 1500, [
        ("Neha Gupta", 5, 5), ("Rohan Desai", 5, 4.5), ("Pooja Reddy", 5, 3), ("Manish Verma", 4, 4),
        ("Divya Menon", 2, 1)]),
    ("Weekend Batch", "Sat-Sun, 8:00 AM - 9:30 AM", 2000, [
        ("Sanjay Kulkarni", 5, 5), ("Meera Joshi", 5, 4), ("Aditya Rao", 4, 2.5), ("Ishita Banerjee", 3, 3)]),
    ("Personal Training", "By appointment", 5000, [
        ("Karan Malhotra", 5, 5), ("Ritu Agarwal", 4, 3.5), ("Nikhil Choudhary", 3, 2)]),
]  # fmt: skip
YOGA_EXPENSES = [
    ("Rent", 15000, 5, 1, "Studio rent"), ("Electricity Bill", 4200, 5, 8, None), ("Water Supply", 1200, 5, 10, None),
    ("Equipment", 8500, 1, 14, "Resistance bands and blocks"), ("Yoga Mats", 6000, 1, 18, "12 new mats"),
    ("Marketing", 3500, 2, 20, "Posters and online ads"), ("Cleaning", 1800, 3, 25, None),
]  # fmt: skip
DANCE = [
    ("Kids Dance", "Mon-Wed-Fri, 5:00 PM - 6:00 PM", 1200, [
        ("Aarav Kapoor", 3, 3), ("Anaya Pillai", 3, 2), ("Vihaan Saxena", 2, 2)]),
    ("Adult Zumba", "Tue-Thu, 7:00 PM - 8:00 PM", 1600, [("Shreya Bose", 3, 2.5), ("Deepak Yadav", 2, 1)]),
]  # fmt: skip
DANCE_EXPENSES = [("Hall Rent", 6000, 3, 2, None), ("Speakers", 4500, 1, 12, "Second-hand pair")]
STARTER = [
    ("Morning Batch", "7:00 AM - 8:00 AM", 1000, [
        ("Rahul Sharma", 3, 3), ("Priya Patel", 3, 2), ("Vikram Singh", 2, 1.5)]),
    ("Evening Batch", "6:00 PM - 7:00 PM", 1200, [
        ("Neha Gupta", 3, 3), ("Arjun Mehta", 3, 1), ("Divya Menon", 1, 0)]),
]  # fmt: skip
STARTER_EXPENSES = [("Rent", 5000, 2, 1, None), ("Electricity Bill", 900, 2, 8, None), ("Supplies", 1500, 1, 15, None)]


def fill(db: Session, business_id: uuid.UUID, groups, expenses, serial: int = 0) -> dict[str, int]:
    """Adds sample rows with one multi-row INSERT per table."""
    now, day, this = utcnow(), today(), month_start(today())
    base = {"is_sample": True, "created_at": now}
    rows: dict = {m: [] for m in (Group, Member, Invoice, Payment, PaymentAllocation, Expense, Reminder)}
    for gi, (group, timing, fee, members) in enumerate(groups):
        gid = uuid.uuid4()
        # created_at keeps the groups in this order
        rows[Group].append({**base, "id": gid, "business_id": business_id, "name": group, "timing": timing,
                            "monthly_fee": fee, "created_at": now + dt.timedelta(milliseconds=gi)})  # fmt: skip
        for name, billed, paid in members:
            mid, n = uuid.uuid4(), len(rows[Member]) + serial
            first = add_months(this, 1 - billed)
            joined = min(first.replace(day=1 + n * 3 % 20), day)
            # Not a real mobile range, so a test reminder can't reach a stranger.
            rows[Member].append({**base, "id": mid, "business_id": business_id, "group_id": gid, "name": name,
                                 "phone": f"+9155500{10101 + n * 137}", "monthly_fee": fee, "joined_on": joined,
                                 "billed_through": this})  # fmt: skip
            for k in range(billed):
                month, iid = add_months(first, k), uuid.uuid4()
                pay = int(fee * min(1, max(0, paid - k)))
                paid_on = min(max(month.replace(day=2 + (n * 5 + k * 3) % 18), joined), day)
                rows[Invoice].append({**base, "id": iid, "member_id": mid, "period": period_of(month), "amount": fee,
                                      "paid_amount": pay, "due_on": due_date(month, joined),
                                      "paid_on": paid_on if pay == fee else None})  # fmt: skip
                if pay:
                    pid = uuid.uuid4()
                    rows[Payment].append({**base, "id": pid, "member_id": mid, "amount": pay,
                                          "method": METHODS[(n + k) % len(METHODS)],
                                          "note": None if pay == fee else "Part payment", "paid_on": paid_on,
                                          "idempotency_key": f"sample-{pid}"})  # fmt: skip
                    rows[PaymentAllocation].append({"payment_id": pid, "invoice_id": iid, "amount": pay})
            if billed - paid >= 1.5:
                rows[Reminder].append({**base, "id": uuid.uuid4(), "member_id": mid, "channel": "whatsapp",
                                       "message": f"Hi {name.split()[0]}, a friendly reminder that your fee is pending. Thank you!"})  # fmt: skip
    for spent_on, amount, months, on, notes in expenses:
        for k in range(months):
            date = add_months(this, -k).replace(day=on)
            rows[Expense].append({**base, "id": uuid.uuid4(), "business_id": business_id, "spent_on": spent_on,
                                  "amount": amount, "date": min(date, day), "notes": notes})  # fmt: skip
    created = {}
    for model, values in rows.items():
        if values:
            db.execute(insert(model).values(values))
            if model is not PaymentAllocation:
                created[model.__tablename__] = len(values)
    return created


def fill_starter(db: Session, business_id: uuid.UUID) -> dict[str, int]:
    return fill(db, business_id, STARTER, STARTER_EXPENSES)


def seed_demo(db: Session) -> dict[str, int]:
    """Creates the demo owner's data, replacing its sample rows. Rows added by hand are kept."""
    owner = db.scalar(select(User).where(User.clerk_id.is_(None), User.phone == DEMO_PHONE).with_for_update())
    if owner is None:
        owner = User(name=DEMO_NAME, phone=DEMO_PHONE, city="Pune", profile_complete=True)
        db.add(owner)
        db.flush()
    created: dict[str, int] = {}
    wanted = [
        ("Yoga by Ankit", "Yoga", YOGA, YOGA_EXPENSES, 0),
        ("Ankit Dance Academy", "Dance", DANCE, DANCE_EXPENSES, 40),
    ]
    have = {b.name: b for b in db.scalars(select(Business).where(Business.owner_id == owner.id))}
    clear_sample(db, [b.id for b in have.values()])
    for i, (name, category, groups, expenses, serial) in enumerate(wanted):
        business = have.get(name)
        if business is None:
            business = Business(
                owner_id=owner.id, name=name, category=category, created_at=utcnow() + dt.timedelta(milliseconds=i)
            )
            db.add(business)
            db.flush()
        for table, n in fill(db, business.id, groups, expenses, serial).items():
            created[table] = created.get(table, 0) + n
    return created


def seed_if_empty(db: Session) -> None:
    if not db.scalar(select(func.count()).select_from(User)):
        seed_demo(db)
