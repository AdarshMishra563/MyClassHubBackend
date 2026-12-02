"""Everything an owner does. Each call checks that the row belongs to the signed-in owner; anything else is 404."""

import datetime as dt
import re
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AfterValidator
from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session

from .. import schemas as s
from ..dates import add_months, due_date, month_start, today
from ..db import get_db
from ..errors import AppError, invalid, not_found
from ..models import Business, Expense, Group, Invoice, Member, Payment, Reminder, User
from ..pdf import statement
from ..security import current_owner, current_user, limiter
from ..seed import fill_starter
from ..services import (
    UNPAID,
    allocate,
    business_out,
    business_select,
    change_fee,
    clear_sample,
    expense_out,
    find,
    group_out,
    group_select,
    invoice_out,
    lock_members,
    member_out,
    member_select,
    one,
    outstanding_of_member,
    owed,
    own,
    own_business,
    own_group_id,
    owned,
    page,
    payment_out,
    reminder_out,
    reminder_text,
    start_billing,
    undo_allocations,
    user_out,
)

router = APIRouter()

Db = Annotated[Session, Depends(get_db)]
Me = Annotated[User, Depends(current_user)]
Owner = Annotated[User, Depends(current_owner)]
Id = uuid.UUID
Q = Annotated[str | None, Query(max_length=100), AfterValidator(lambda v: s.clean(v.strip()) if v else None)]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


def apply(row, changes: dict) -> None:
    for key, value in changes.items():
        setattr(row, key, value)


def listing(rows, total: int, out) -> dict:
    return {"items": [out(r) for r in rows], "total": total}


# Account


@router.get("/me", tags=["account"])
def get_me(user: Me):
    return user_out(user)


@router.patch("/me", tags=["account"])
def patch_me(body: s.MePatch, user: Me, db: Db):
    apply(user, body.changes())
    db.commit()
    return user_out(user)


@router.post("/me/complete-profile", status_code=201, tags=["account"])
def complete_profile(body: s.ProfileIn, me: Me, db: Db):
    user = db.scalar(
        select(User).where(User.id == me.id).with_for_update().execution_options(populate_existing=True)
    )
    if user is None:
        raise not_found("Account not found")
    if user.profile_complete:
        raise AppError(409, "already_complete", "Your profile is already set up.")
    user.name, user.phone, user.profile_complete = body.name, body.phone, True
    user.city = body.city or user.city
    user.email = body.email or user.email
    business = Business(owner_id=user.id, name=body.business.name, category=body.business.category)
    db.add(business)
    db.flush()
    if body.group:
        db.add(Group(business_id=business.id, **body.group.model_dump()))
        db.flush()
    created = fill_starter(db, business.id) if body.with_sample_data else {}
    db.commit()
    counts = (created.get("members", 0), created.get("groups", 0) + bool(body.group), bool(created))
    return {"user": user_out(user), "business": business_out(business, *counts)}


@router.delete("/me", status_code=204, tags=["account"])
def delete_me(user: Me, db: Db):
    db.execute(delete(User).where(User.id == user.id))
    db.commit()
    return Response(status_code=204)


# Businesses


@router.get("/businesses", tags=["businesses"])
def list_businesses(user: Owner, db: Db, q: Q = None, limit: Limit = 50, offset: Offset = 0):
    stmt = business_select().where(Business.owner_id == user.id).order_by(Business.created_at, Business.id)
    if q:
        stmt = stmt.where(find(Business.name, q))
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: business_out(*r[:4]))


@router.post("/businesses", status_code=201, tags=["businesses"])
def add_business(body: s.BusinessIn, user: Owner, db: Db):
    business = Business(owner_id=user.id, **body.model_dump())
    db.add(business)
    db.commit()
    return business_out(business)


@router.patch("/businesses/{bid}", tags=["businesses"])
def patch_business(bid: Id, body: s.BusinessPatch, user: Owner, db: Db):
    apply(own_business(db, user, bid), body.changes())
    db.flush()
    row = one(db, business_select().where(Business.id == bid), "Business")
    db.commit()
    return business_out(*row)


@router.delete("/businesses/{bid}", status_code=204, tags=["businesses"])
def delete_business(bid: Id, user: Owner, db: Db):
    own_business(db, user, bid)
    db.execute(delete(Business).where(Business.id == bid, Business.owner_id == user.id))
    db.commit()
    return Response(status_code=204)


@router.delete("/businesses/{bid}/sample-data", tags=["businesses"])
def delete_sample(bid: Id, user: Owner, db: Db):
    own_business(db, user, bid)
    deleted = sum(clear_sample(db, [bid]).values())
    db.commit()
    return {"deleted": deleted}


@router.get("/businesses/{bid}/dashboard", tags=["businesses"])
def dashboard(bid: Id, user: Owner, db: Db, month: str | None = None):
    own_business(db, user, bid)
    members = select(Member.id).where(Member.business_id == bid)
    paid, spent, unpaid = [Payment.member_id.in_(members)], [Expense.business_id == bid], [Invoice.member_id.in_(members), UNPAID]
    if month is not None:
        if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", month):
            raise invalid("month: use YYYY-MM")
        first = dt.date.fromisoformat(month + "-01")
        last = add_months(first, 1) - dt.timedelta(days=1)
        paid.append(Payment.paid_on.between(first, last))
        spent.append(Expense.date.between(first, last))
        unpaid.append(Invoice.period == month)

    def total(expr, model, where):
        return select(func.coalesce(expr, 0)).select_from(model).where(*where).scalar_subquery()

    row = db.execute(
        select(
            total(func.sum(Payment.amount), Payment, paid),
            total(func.sum(Invoice.amount - Invoice.paid_amount), Invoice, unpaid),
            total(func.sum(Expense.amount), Expense, spent),
            total(func.count(), Member, [Member.business_id == bid]),
            total(func.count(), Group, [Group.business_id == bid]),
            total(func.count(Invoice.member_id.distinct()), Invoice, unpaid),
        )
    ).one()
    collected, outstanding, expenses, member_count, group_count, due_count = map(int, row)
    return {
        "collected": collected,
        "outstanding": outstanding,
        "expenses": expenses,
        "profit": collected - expenses,
        "memberCount": member_count,
        "groupCount": group_count,
        "dueMemberCount": due_count,
    }


# Groups


@router.get("/businesses/{bid}/groups", tags=["groups"])
def list_groups(bid: Id, user: Owner, db: Db, q: Q = None, limit: Limit = 50, offset: Offset = 0):
    own_business(db, user, bid)
    stmt = group_select().where(Group.business_id == bid).order_by(Group.created_at, Group.id)
    if q:
        stmt = stmt.where(find(Group.name, q))
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: group_out(*r[:2]))


@router.post("/businesses/{bid}/groups", status_code=201, tags=["groups"])
def add_group(bid: Id, body: s.GroupIn, user: Owner, db: Db):
    own_business(db, user, bid)
    group = Group(business_id=bid, **body.model_dump())
    db.add(group)
    db.commit()
    return group_out(group)


@router.patch("/groups/{gid}", tags=["groups"])
def patch_group(gid: Id, body: s.GroupPatch, user: Owner, db: Db):
    apply(own(db, user, Group, gid), body.changes())
    db.flush()
    row = one(db, group_select().where(Group.id == gid), "Group")
    db.commit()
    return group_out(*row)


@router.delete("/groups/{gid}", status_code=204, tags=["groups"])
def delete_group(gid: Id, user: Owner, db: Db):
    own(db, user, Group, gid, lock=True)
    db.execute(delete(Group).where(Group.id == gid))
    db.commit()
    return Response(status_code=204)


# Members


def full_member(db: Session, user: User, mid: Id) -> dict:
    stmt = member_select().join(Business, Business.id == Member.business_id)
    return member_out(*one(db, stmt.where(Member.id == mid, Business.owner_id == user.id), "Member"))


@router.get("/businesses/{bid}/members", tags=["members"])
def list_members(
    bid: Id,
    user: Owner,
    db: Db,
    q: Q = None,
    group_id: Annotated[Id | None, Query(alias="groupId")] = None,
    status: Literal["due", "paid"] | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
):
    own_business(db, user, bid)
    stmt = member_select().where(Member.business_id == bid).order_by(func.lower(Member.name), Member.id)
    if q:
        digits = re.sub(r"[^0-9]", "", q)
        phone = [find(Member.phone, digits)] if digits else []
        stmt = stmt.where(or_(find(Member.name, q), *phone))
    if group_id:
        stmt = stmt.where(Member.group_id == group_id)
    if status:
        due = exists().where(Invoice.member_id == Member.id, UNPAID).correlate(Member)
        stmt = stmt.where(due if status == "due" else ~due)
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: member_out(*r[:3]))


@router.post("/businesses/{bid}/members", status_code=201, tags=["members"])
def add_member(bid: Id, body: s.MemberIn, user: Owner, db: Db):
    own_business(db, user, bid)
    own_group_id(db, bid, body.group_id)
    member = Member(business_id=bid, **body.model_dump())
    member.joined_on = member.joined_on or today()
    start_billing(db, member)
    db.commit()
    return full_member(db, user, member.id)


@router.get("/members/{mid}", tags=["members"])
def get_member(mid: Id, user: Owner, db: Db):
    return full_member(db, user, mid)


@router.patch("/members/{mid}", tags=["members"])
def patch_member(mid: Id, body: s.MemberPatch, user: Owner, db: Db):
    member = own(db, user, Member, mid, lock=True)
    changes = body.changes()
    own_group_id(db, member.business_id, changes.get("group_id"))
    new_fee = "monthly_fee" in changes and changes["monthly_fee"] != member.monthly_fee
    apply(member, changes)
    if new_fee:
        change_fee(db, member)
    db.commit()
    return full_member(db, user, mid)


@router.delete("/members/{mid}", status_code=204, tags=["members"])
def delete_member(mid: Id, user: Owner, db: Db):
    own(db, user, Member, mid, lock=True)
    db.execute(delete(Member).where(Member.id == mid))
    db.commit()
    return Response(status_code=204)


@router.get("/members/{mid}/fee-status", tags=["members"])
def fee_status(mid: Id, user: Owner, db: Db):
    stmt = member_select().join(Business, Business.id == Member.business_id)
    member, group_name, outstanding = one(
        db, stmt.where(Member.id == mid, Business.owner_id == user.id), "Member"
    )
    invoices = db.scalars(select(Invoice).where(Invoice.member_id == mid).order_by(Invoice.period.desc())).all()
    unpaid = [i for i in invoices if i.paid_amount < i.amount]
    if unpaid:
        next_due = unpaid[-1].due_on
    else:
        next_due = due_date(add_months(max(member.billed_through, add_months(month_start(today()), -1)), 1), member.joined_on)
    return {
        "member": member_out(member, group_name, outstanding),
        "monthlyFee": member.monthly_fee,
        "outstanding": int(outstanding),
        "lastPaymentOn": db.scalar(select(func.max(Payment.paid_on)).where(Payment.member_id == mid)),
        "nextDueOn": next_due,
        "invoices": [invoice_out(i) for i in invoices],
    }


# Invoices and payments


@router.get("/members/{mid}/invoices", tags=["payments"])
def list_invoices(mid: Id, user: Owner, db: Db, limit: Limit = 50, offset: Offset = 0):
    own(db, user, Member, mid)
    stmt = select(Invoice).where(Invoice.member_id == mid).order_by(Invoice.period.desc())
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: invoice_out(r[0]))


@router.get("/members/{mid}/payments", tags=["payments"])
def member_payments(mid: Id, user: Owner, db: Db, limit: Limit = 50, offset: Offset = 0):
    member = own(db, user, Member, mid)
    stmt = select(Payment).where(Payment.member_id == mid).order_by(Payment.paid_on.desc(), Payment.created_at.desc())
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: payment_out(r[0], member.name))


@router.get("/businesses/{bid}/payments", tags=["payments"])
def business_payments(bid: Id, user: Owner, db: Db, q: Q = None, limit: Limit = 50, offset: Offset = 0):
    own_business(db, user, bid)
    stmt = (
        select(Payment, Member.name)
        .join(Member, Member.id == Payment.member_id)
        .where(Member.business_id == bid)
        .order_by(Payment.paid_on.desc(), Payment.created_at.desc(), Payment.id)
    )
    if q:
        stmt = stmt.where(or_(find(Member.name, q), find(Payment.note, q)))
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: payment_out(r[0], r[1]))


@router.post("/members/{mid}/payments", status_code=201, tags=["payments"])
def add_payment(mid: Id, body: s.PaymentIn, user: Owner, db: Db):
    member = own(db, user, Member, mid, lock=True)
    payment = db.scalar(
        select(Payment).where(Payment.member_id == mid, Payment.idempotency_key == body.idempotency_key)
    )
    if payment is not None:
        return {"payment": payment_out(payment, member.name), "outstanding": owed(db, mid)}
    payment = Payment(member_id=mid, is_sample=member.is_sample, **body.model_dump())
    payment.paid_on = payment.paid_on or today()
    db.add(payment)
    db.flush()
    outstanding = allocate(db, payment)
    db.commit()
    return {"payment": payment_out(payment, member.name), "outstanding": outstanding}


@router.delete("/payments/{pid}", status_code=204, tags=["payments"])
def delete_payment(pid: Id, user: Owner, db: Db):
    stmt = select(Payment.member_id).join(Member, Member.id == Payment.member_id).where(Payment.id == pid)
    lock_members(db, [one(db, owned(stmt, Member, user), "Payment")[0]])
    if not db.scalar(select(Payment.id).where(Payment.id == pid).with_for_update()):
        raise not_found("Payment not found")
    undo_allocations(db, [pid])
    db.execute(delete(Payment).where(Payment.id == pid))
    db.commit()
    return Response(status_code=204)


@router.get("/members/{mid}/statement.pdf", tags=["payments"])
def statement_pdf(mid: Id, user: Owner, db: Db):
    limiter.hit(f"pdf:{user.id}", 30, 60)
    stmt = (
        select(Member, Group.name, Business.name, outstanding_of_member())
        .join(Business, Business.id == Member.business_id)
        .outerjoin(Group, Group.id == Member.group_id)
        .where(Member.id == mid, Business.owner_id == user.id)
    )
    member, group_name, business_name, outstanding = one(db, stmt, "Member")
    invoices = db.scalars(select(Invoice).where(Invoice.member_id == mid).order_by(Invoice.period.desc()).limit(120)).all()
    payments = db.scalars(select(Payment).where(Payment.member_id == mid).order_by(Payment.paid_on.desc()).limit(240)).all()
    data = statement(business_name, member, group_name, int(outstanding), [invoice_out(i) for i in invoices], payments)
    name = re.sub(r"[^A-Za-z0-9]+", "-", member.name).strip("-").lower() or "member"
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="statement-{name}.pdf"'},
    )


# Reminders


@router.post("/members/{mid}/reminders/preview", tags=["reminders"])
def preview_reminder(mid: Id, body: s.ReminderPreviewIn, user: Owner, db: Db):
    member = own(db, user, Member, mid)
    business = db.scalar(select(Business.name).where(Business.id == member.business_id))
    return {"message": reminder_text(db, member, business)}


@router.post("/members/{mid}/reminders", status_code=201, tags=["reminders"])
def add_reminder(mid: Id, body: s.ReminderIn, user: Owner, db: Db):
    member = own(db, user, Member, mid)
    reminder = Reminder(member_id=mid, is_sample=member.is_sample, **body.model_dump())
    db.add(reminder)
    db.commit()
    return reminder_out(reminder, member.phone)


@router.get("/members/{mid}/reminders", tags=["reminders"])
def list_reminders(mid: Id, user: Owner, db: Db, limit: Limit = 50, offset: Offset = 0):
    member = own(db, user, Member, mid)
    stmt = select(Reminder).where(Reminder.member_id == mid).order_by(Reminder.created_at.desc(), Reminder.id)
    rows, total = page(db, stmt, limit, offset)
    return listing(rows, total, lambda r: reminder_out(r[0], member.phone))


# Expenses


@router.get("/businesses/{bid}/expenses", tags=["expenses"])
def list_expenses(
    bid: Id,
    user: Owner,
    db: Db,
    from_: Annotated[dt.date | None, Query(alias="from")] = None,
    to: dt.date | None = None,
    q: Q = None,
    limit: Limit = 50,
    offset: Offset = 0,
):
    own_business(db, user, bid)
    where = [Expense.business_id == bid]
    if from_:
        where.append(Expense.date >= from_)
    if to:
        where.append(Expense.date <= to)
    if q:
        where.append(or_(find(Expense.spent_on, q), find(Expense.notes, q)))
    total_sum = select(func.coalesce(func.sum(Expense.amount), 0)).where(*where).scalar_subquery()
    stmt = (
        select(Expense, total_sum.label("sum"))
        .where(*where)
        .order_by(Expense.date.desc(), Expense.created_at.desc(), Expense.id)
    )
    rows, total = page(db, stmt, limit, offset)
    amount = rows[0][1] if rows else db.scalar(select(total_sum)) if offset else 0
    return {**listing(rows, total, lambda r: expense_out(r[0])), "sum": int(amount)}


@router.post("/businesses/{bid}/expenses", status_code=201, tags=["expenses"])
def add_expense(bid: Id, body: s.ExpenseIn, user: Owner, db: Db):
    own_business(db, user, bid)
    expense = Expense(business_id=bid, **body.model_dump())
    db.add(expense)
    db.commit()
    return expense_out(expense)


@router.patch("/expenses/{eid}", tags=["expenses"])
def patch_expense(eid: Id, body: s.ExpensePatch, user: Owner, db: Db):
    expense = own(db, user, Expense, eid, lock=True)
    apply(expense, body.changes())
    db.commit()
    return expense_out(expense)


@router.delete("/expenses/{eid}", status_code=204, tags=["expenses"])
def delete_expense(eid: Id, user: Owner, db: Db):
    own(db, user, Expense, eid, lock=True)
    db.execute(delete(Expense).where(Expense.id == eid))
    db.commit()
    return Response(status_code=204)
