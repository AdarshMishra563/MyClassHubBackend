"""Shared queries and money logic."""

import datetime as dt
import uuid
from urllib.parse import quote

from sqlalchemy import Select, and_, delete, exists, func, or_, select, text, update
from sqlalchemy.orm import Session

from .dates import add_months, due_date, inr, label, month_start, period_of, stamp, today
from .errors import AppError, not_found
from .models import Business, Expense, Group, Invoice, Member, Payment, PaymentAllocation, Reminder, User

UNPAID = Invoice.paid_amount < Invoice.amount

# JSON


def user_out(u: User) -> dict:
    return {
        "id": u.id,
        "clerkId": u.clerk_id,
        "email": u.email,
        "name": u.name,
        "phone": u.phone,
        "city": u.city,
        "profileComplete": u.profile_complete,
        "createdAt": stamp(u.created_at),
    }


def business_out(b: Business, members: int = 0, groups: int = 0, sample: bool = False) -> dict:
    return {
        "id": b.id,
        "name": b.name,
        "category": b.category,
        "memberCount": members,
        "groupCount": groups,
        "hasSampleData": sample,
        "createdAt": stamp(b.created_at),
    }


def group_out(g: Group, members: int = 0) -> dict:
    return {
        "id": g.id,
        "businessId": g.business_id,
        "name": g.name,
        "timing": g.timing,
        "monthlyFee": g.monthly_fee,
        "memberCount": members,
        "isSample": g.is_sample,
    }


def initials(name: str) -> str:
    words = name.split()
    return "".join(w[0] for w in (words[:1] + words[1:][-1:])).upper() or "?"


def member_out(m: Member, group_name: str | None, outstanding: int) -> dict:
    return {
        "id": m.id,
        "businessId": m.business_id,
        "groupId": m.group_id,
        "groupName": group_name,
        "name": m.name,
        "initials": initials(m.name),
        "phone": m.phone,
        "monthlyFee": m.monthly_fee,
        "joinedOn": m.joined_on,
        "outstanding": int(outstanding),
        "hasDue": outstanding > 0,
        "isSample": m.is_sample,
    }


def invoice_out(i: Invoice) -> dict:
    status = "paid" if i.paid_amount >= i.amount else "partial" if i.paid_amount else "due"
    return {
        "id": i.id,
        "memberId": i.member_id,
        "period": i.period,
        "label": label(i.period),
        "amount": i.amount,
        "paidAmount": i.paid_amount,
        "status": status,
        "dueOn": i.due_on,
        "paidOn": i.paid_on,
    }


def payment_out(p: Payment, member_name: str) -> dict:
    return {
        "id": p.id,
        "memberId": p.member_id,
        "memberName": member_name,
        "amount": p.amount,
        "method": p.method,
        "note": p.note,
        "paidOn": p.paid_on,
        "isSample": p.is_sample,
    }


def expense_out(e: Expense) -> dict:
    return {
        "id": e.id,
        "businessId": e.business_id,
        "spentOn": e.spent_on,
        "amount": e.amount,
        "date": e.date,
        "notes": e.notes,
        "isSample": e.is_sample,
    }


def reminder_link(phone: str, channel: str, message: str) -> str:
    if channel == "whatsapp":
        return f"https://wa.me/{phone.lstrip('+')}?text={quote(message, safe='')}"
    return f"sms:{phone}?body={quote(message, safe='')}"


def reminder_out(r: Reminder, phone: str) -> dict:
    return {
        "id": r.id,
        "channel": r.channel,
        "message": r.message,
        "createdAt": stamp(r.created_at),
        "link": reminder_link(phone, r.channel, r.message),
    }


# Queries


def outstanding_of_member():
    return (
        select(func.coalesce(func.sum(Invoice.amount - Invoice.paid_amount), 0))
        .where(Invoice.member_id == Member.id, UNPAID)
        .correlate(Member)
        .scalar_subquery()
    )


def member_select() -> Select:
    """Rows of (Member, group name, outstanding)."""
    return select(Member, Group.name.label("group_name"), outstanding_of_member().label("outstanding")).outerjoin(
        Group, Group.id == Member.group_id
    )


def count_of(model, *where):
    return select(func.count()).select_from(model).where(*where).correlate(Business, Group, User).scalar_subquery()


def business_select() -> Select:
    """Rows of (Business, members, groups, has sample data)."""
    sample = or_(
        *(exists().where(m.business_id == Business.id, m.is_sample).correlate(Business) for m in (Group, Member, Expense))
    )
    return select(
        Business,
        count_of(Member, Member.business_id == Business.id).label("member_count"),
        count_of(Group, Group.business_id == Business.id).label("group_count"),
        sample.label("has_sample"),
    )


def group_select() -> Select:
    """Rows of (Group, members)."""
    return select(Group, count_of(Member, Member.group_id == Group.id).label("member_count"))


def page(db: Session, stmt: Select, limit: int, offset: int):
    """Rows and the total, in one round trip. The total is each row's last column."""
    rows = db.execute(stmt.add_columns(func.count().over().label("total")).limit(limit).offset(offset)).all()
    if rows:
        return rows, rows[0][-1]
    if not offset:
        return rows, 0
    return rows, db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))


def find(column, q: str | None):
    return column.icontains(q, autoescape=True)


def one(db: Session, stmt: Select, what: str):
    row = db.execute(stmt).first()
    if row is None:
        raise not_found(f"{what} not found")
    return row


# Ownership: every owner query goes through one of these


def own_business(db: Session, user: User, bid: uuid.UUID) -> Business:
    return one(db, select(Business).where(Business.id == bid, Business.owner_id == user.id), "Business")[0]


def owned(stmt: Select, model, user: User) -> Select:
    """Limits a select on a business's rows to this owner."""
    return stmt.join(Business, Business.id == model.business_id).where(Business.owner_id == user.id)


def own(db: Session, user: User, model, row_id: uuid.UUID, lock: bool = False):
    stmt = owned(select(model).where(model.id == row_id), model, user)
    return one(db, stmt.with_for_update(of=model) if lock else stmt, model.__name__)[0]


def own_group_id(db: Session, business_id: uuid.UUID, group_id: uuid.UUID | None) -> None:
    if group_id is not None:
        one(db, select(Group.id).where(Group.id == group_id, Group.business_id == business_id), "Group")


# Invoices

RUN_BILLING = text(
    """
    WITH due AS (
        SELECT id, billed_through FROM members WHERE billed_through < :month FOR UPDATE
    ), billed AS (
        UPDATE members m SET billed_through = :month FROM due WHERE m.id = due.id
        RETURNING m.id, m.monthly_fee, m.joined_on, m.is_sample, due.billed_through AS before
    )
    INSERT INTO invoices (id, member_id, period, amount, paid_amount, due_on, is_sample, created_at)
    SELECT gen_random_uuid(), b.id, to_char(d, 'YYYY-MM'), b.monthly_fee, 0,
           greatest(d::date + 4, b.joined_on), b.is_sample, now()
    FROM billed b, generate_series(b.before + interval '1 month', CAST(:month AS date), interval '1 month') AS d
    WHERE b.monthly_fee > 0
    ON CONFLICT (member_id, period) DO NOTHING
    """
)


def run_billing(db: Session, day: dt.date | None = None) -> int:
    """Makes every missing invoice up to this month. Safe to run twice or at the same time."""
    return db.execute(RUN_BILLING, {"month": month_start(day or today())}).rowcount


def new_invoice(member: Member, month: dt.date) -> Invoice:
    return Invoice(
        member_id=member.id,
        period=period_of(month),
        amount=member.monthly_fee,
        due_on=due_date(month, member.joined_on),
        is_sample=member.is_sample,
    )


def start_billing(db: Session, member: Member) -> None:
    """For a new member: bill this month, or wait for the month they join."""
    this = month_start(today())
    first = max(this, month_start(member.joined_on))
    member.billed_through = first if first == this else add_months(first, -1)
    db.add(member)
    db.flush()
    if first == this and member.monthly_fee > 0:
        db.add(new_invoice(member, this))


def change_fee(db: Session, member: Member) -> None:
    """Applies a changed fee to this month's invoice if nothing was paid on it yet. The member row must be locked."""
    this = month_start(today())
    invoice = db.scalar(
        select(Invoice).where(Invoice.member_id == member.id, Invoice.period == period_of(this)).with_for_update()
    )
    if invoice is None:
        if member.monthly_fee > 0 and member.billed_through >= this >= month_start(member.joined_on):
            db.add(new_invoice(member, this))
    elif invoice.paid_amount == 0:
        if member.monthly_fee > 0:
            invoice.amount = member.monthly_fee
        else:
            db.delete(invoice)


# Payments. The member row is always locked first, so payments of one member never run at the same time.


def lock_members(db: Session, ids) -> None:
    db.execute(select(Member.id).where(Member.id.in_(ids)).order_by(Member.id).with_for_update())


def owed(db: Session, member_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.coalesce(func.sum(Invoice.amount - Invoice.paid_amount), 0)).where(
                Invoice.member_id == member_id, UNPAID
            )
        )
    )


def allocate(db: Session, payment: Payment) -> int:
    """Pays the oldest unpaid invoices first; returns what is still owed. The payment must be flushed."""
    invoices = db.scalars(
        select(Invoice).where(Invoice.member_id == payment.member_id, UNPAID).order_by(Invoice.period).with_for_update()
    ).all()
    total = sum(i.amount - i.paid_amount for i in invoices)
    if payment.amount > total:
        raise AppError(409, "overpayment", f"Only Rs. {inr(total)} is outstanding.")
    left = payment.amount
    for i in invoices:
        if not left:
            break
        part = min(left, i.amount - i.paid_amount)
        left -= part
        i.paid_amount += part
        if i.paid_amount == i.amount:
            i.paid_on = payment.paid_on
        db.add(PaymentAllocation(payment_id=payment.id, invoice_id=i.id, amount=part))
    return total - payment.amount


def undo_allocations(db: Session, payment_ids) -> None:
    """The invoices these payments paid become due again."""
    sums = (
        select(PaymentAllocation.invoice_id, func.sum(PaymentAllocation.amount).label("total"))
        .where(PaymentAllocation.payment_id.in_(payment_ids))
        .group_by(PaymentAllocation.invoice_id)
        .subquery()
    )
    db.execute(
        update(Invoice)
        .where(Invoice.id == sums.c.invoice_id)
        .values(paid_amount=Invoice.paid_amount - sums.c.total, paid_on=None)
        .execution_options(synchronize_session=False)
    )
    db.execute(delete(PaymentAllocation).where(PaymentAllocation.payment_id.in_(payment_ids)))


# Sample data


def sample_filters(business_ids):
    """Every sample row in these businesses, children first."""
    members = select(Member.id).where(Member.business_id.in_(business_ids))
    return {
        "reminders": (Reminder, and_(Reminder.is_sample, Reminder.member_id.in_(members))),
        "payments": (Payment, and_(Payment.is_sample, Payment.member_id.in_(members))),
        "invoices": (Invoice, and_(Invoice.is_sample, Invoice.member_id.in_(members))),
        "members": (Member, and_(Member.is_sample, Member.business_id.in_(business_ids))),
        "groups": (Group, and_(Group.is_sample, Group.business_id.in_(business_ids))),
        "expenses": (Expense, and_(Expense.is_sample, Expense.business_id.in_(business_ids))),
    }


def clear_sample(db: Session, business_ids) -> dict[str, int]:
    filters = sample_filters(business_ids)
    db.execute(
        select(Member.id)
        .where(Member.business_id.in_(business_ids), Member.is_sample)
        .order_by(Member.id)
        .with_for_update()
    )
    payment, where = filters["payments"]
    undo_allocations(db, select(payment.id).where(where))
    deleted = {}
    for name, (model, where) in filters.items():
        n = db.execute(delete(model).where(where).execution_options(synchronize_session=False)).rowcount
        if n:
            deleted[name] = n
    return deleted


# Reminders


def reminder_text(db: Session, member: Member, business_name: str) -> str:
    invoices = db.scalars(select(Invoice).where(Invoice.member_id == member.id, UNPAID).order_by(Invoice.period)).all()
    first = member.name.split()[0]
    if not invoices:
        return f"Hi {first}, your fees at {business_name} are fully paid. Thank you!"
    total = sum(i.amount - i.paid_amount for i in invoices)
    months = label(invoices[0].period)
    if len(invoices) > 1:
        months += f" to {label(invoices[-1].period)}"
    return (
        f"Hi {first}, a friendly reminder from {business_name}: your fee of ₹{inr(total)} for {months} is pending. "
        "Please pay at your convenience. Thank you!"
    )
