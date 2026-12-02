"""Admin API: login, the same five calls for every resource, sample data, admin accounts and the audit log."""

import datetime as dt
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Select, String, cast, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import schemas as s
from ..dates import stamp
from ..db import get_db
from ..errors import AppError, invalid, not_found, readable, unauthorized
from ..models import (
    Admin,
    AdminLoginAttempt,
    AuditLog,
    Business,
    Expense,
    Group,
    Invoice,
    Member,
    Payment,
    PaymentAllocation,
    Reminder,
    User,
    utcnow,
)
from ..security import (
    ADMIN_TOKEN_HOURS,
    AdminSession,
    admin_token,
    check_password,
    client_ip,
    current_admin,
    end_admin_sessions,
    hasher,
    limiter,
    open_admin_session,
    random_password,
    signed_in_admin,
)
from ..seed import seed_demo
from ..services import (
    UNPAID,
    allocate,
    business_out,
    business_select,
    change_fee,
    clear_sample,
    count_of,
    expense_out,
    find,
    group_out,
    group_select,
    invoice_out,
    lock_members,
    member_out,
    member_select,
    one,
    own_group_id,
    page,
    payment_out,
    undo_allocations,
    user_out,
)
from .owner import Limit, Offset, Q, apply

router = APIRouter(tags=["admin"])

Db = Annotated[Session, Depends(get_db)]
Me = Annotated[Admin, Depends(current_admin)]
SignedIn = Annotated[Admin, Depends(signed_in_admin)]  # also while the password must still be changed
Id = uuid.UUID

MAX_TRIES = 5
LOCK_MINUTES = 15


def audit(db: Session, admin: Admin, action: str, resource: str, resource_id=None, details: dict | None = None) -> None:
    db.add(
        AuditLog(
            admin_id=admin.id,
            admin=admin.username,
            action=action,
            resource=resource,
            resource_id=str(resource_id) if resource_id else None,
            details=details or {},
        )
    )


# Login


def admin_short(a: Admin) -> dict:
    return {"id": a.id, "username": a.username, "name": a.name, "mustChangePassword": a.must_change_password}


def admin_out(a: Admin) -> dict:
    return {
        **admin_short(a),
        "active": a.active,
        "lastLoginAt": stamp(a.last_login_at),
        "createdAt": stamp(a.created_at),
    }


def locked_error(until: dt.datetime) -> AppError:
    wait = max(1, int((until - utcnow()).total_seconds()))
    return AppError(
        429, "admin_locked", "Too many wrong tries. Please try again later.", {"Retry-After": str(wait)}
    )


@router.post("/login")
def login(body: s.LoginIn, request: Request, db: Db):
    limiter.hit(f"admin-login:{client_ip(request)}", 30, 600)
    username = body.username.lower()
    # The row stays locked until the answer, so parallel guesses are counted one by one.
    db.execute(insert(AdminLoginAttempt).values(username=username).on_conflict_do_nothing())
    attempt = db.scalar(
        select(AdminLoginAttempt).where(AdminLoginAttempt.username == username).with_for_update()
    )
    now = utcnow()
    if attempt is None:  # removed by the hourly clean-up in between
        raise AppError(409, "conflict", "Please try again.")
    if attempt.locked_until and attempt.locked_until > now:
        raise locked_error(attempt.locked_until)
    if attempt.locked_until or attempt.updated_at < now - dt.timedelta(minutes=LOCK_MINUTES):
        attempt.failed, attempt.locked_until = 0, None
    admin = db.scalar(select(Admin).where(Admin.username == username).with_for_update())
    if not check_password(admin.password_hash if admin else None, body.password):
        attempt.failed, attempt.updated_at = attempt.failed + 1, now
        if attempt.failed >= MAX_TRIES:
            attempt.locked_until = now + dt.timedelta(minutes=LOCK_MINUTES)
        db.commit()
        raise AppError(401, "invalid_credentials", "Wrong email or password.")
    db.delete(attempt)
    if not admin.active:
        db.commit()
        raise AppError(403, "account_disabled", "This admin account is disabled.")
    admin.last_login_at = now
    token = open_admin_session(db, admin)
    db.commit()
    return {"token": token, "expiresInSec": ADMIN_TOKEN_HOURS * 3600, "admin": admin_short(admin)}


@router.post("/logout", status_code=204)
def logout(request: Request, _: SignedIn, db: Db):
    db.execute(delete(AdminSession).where(AdminSession.token_hash == admin_token(request)))
    db.commit()
    return Response(status_code=204)


@router.get("/me")
def me(admin: SignedIn):
    return admin_short(admin)


@router.post("/password", status_code=204)
def change_password(body: s.PasswordIn, request: Request, me: SignedIn, db: Db):
    limiter.hit(f"admin-password:{me.id}", 10, 600)
    admin = lock_admin(db, me.id)
    if not check_password(admin.password_hash, body.current):
        raise AppError(403, "invalid_credentials", "The current password is wrong.")
    if body.new == body.current:
        raise invalid("new: choose a different password")
    admin.password_hash, admin.must_change_password = hasher.hash(body.new), False
    end_admin_sessions(db, admin.id, keep=admin_token(request))
    audit(db, admin, "password", "admins", admin.id)
    db.commit()
    return Response(status_code=204)


# Admin accounts


def lock_admin(db: Session, admin_id: Id) -> Admin:
    admin = db.scalar(
        select(Admin).where(Admin.id == admin_id).with_for_update().execution_options(populate_existing=True)
    )
    if admin is None:
        raise not_found("Admin not found")
    return admin


def guard_removal(db: Session, me: Admin, admin_id: Id) -> Admin:
    """Locks all active admins (in order), so two admins can't remove each other at the same time."""
    if admin_id == me.id:
        raise AppError(409, "cannot_change_self", "You can't do this to your own account.")
    active = db.scalars(select(Admin.id).where(Admin.active).order_by(Admin.id).with_for_update()).all()
    if me.id not in active:  # someone removed us while we were waiting
        raise unauthorized()
    admin = lock_admin(db, admin_id)
    if admin.active and len(active) <= 1:
        raise AppError(409, "last_admin", "The last active admin can't be removed.")
    return admin


def create_admin(db: Session, me: Admin, email: str, name: str | None, password: str | None, user_id=None) -> dict:
    username = email.strip().lower()
    password = password or random_password()
    admin_id = db.scalar(
        insert(Admin)
        .values(
            id=uuid.uuid4(),
            username=username,
            name=name,
            password_hash=hasher.hash(password),
            must_change_password=True,
            user_id=user_id,
        )
        .on_conflict_do_nothing(index_elements=["username"])
        .returning(Admin.id)
    )
    if admin_id is None:
        raise AppError(409, "already_admin", "This email already has an admin account.")
    admin = db.get(Admin, admin_id)
    audit(db, me, "grant" if user_id else "create", "admins", admin_id, {"username": username})
    db.commit()
    return {**admin_out(admin), "temporaryPassword": password}


@router.get("/admins")
def list_admins(_: Me, db: Db, q: Q = None, limit: Limit = 50, offset: Offset = 0):
    stmt = select(Admin).order_by(Admin.created_at, Admin.id)
    if q:
        stmt = stmt.where(or_(find(Admin.username, q), find(Admin.name, q)))
    rows, total = page(db, stmt, limit, offset)
    return {"items": [admin_out(r[0]) for r in rows], "total": total}


@router.post("/admins", status_code=201)
def add_admin(body: s.AdminIn, me: Me, db: Db):
    return create_admin(db, me, body.email, body.name, body.temporary_password)


@router.post("/users/{uid}/grant-admin", status_code=201)
def grant_admin(uid: Id, me: Me, db: Db):
    user = db.scalar(select(User).where(User.id == uid).with_for_update())
    if user is None:
        raise not_found("User not found")
    if db.scalar(select(Admin.id).where(Admin.user_id == uid)):
        raise AppError(409, "already_admin", "This owner is already an admin.")
    if not user.email:
        raise AppError(422, "no_email", "This owner has no email yet.")
    return create_admin(db, me, user.email, user.name, None, uid)


@router.patch("/admins/{aid}")
def patch_admin(aid: Id, body: s.AdminEdit, me: Me, db: Db):
    changes = body.model_dump(exclude_unset=True)
    if changes.get("active") is None:
        changes.pop("active", None)
    off = changes.get("active") is False
    admin = guard_removal(db, me, aid) if off else lock_admin(db, aid)
    apply(admin, changes)
    if off:
        end_admin_sessions(db, aid)
    audit(db, me, "update", "admins", aid, {"username": admin.username, **changes})
    db.commit()
    return admin_out(admin)


@router.post("/admins/{aid}/reset-password")
def reset_password(aid: Id, me: Me, db: Db):
    if aid == me.id:
        raise AppError(409, "cannot_change_self", "Change your own password with the current one.")
    admin = lock_admin(db, aid)
    password = random_password()
    admin.password_hash, admin.must_change_password = hasher.hash(password), True
    end_admin_sessions(db, aid)
    db.execute(delete(AdminLoginAttempt).where(AdminLoginAttempt.username == admin.username))
    audit(db, me, "reset_password", "admins", aid, {"username": admin.username})
    db.commit()
    return {**admin_out(admin), "temporaryPassword": password}


@router.delete("/admins/{aid}", status_code=204)
def delete_admin(aid: Id, me: Me, db: Db):
    admin = guard_removal(db, me, aid)
    audit(db, me, "delete", "admins", aid, {"username": admin.username})
    db.execute(delete(Admin).where(Admin.id == aid))  # sessions cascade
    db.commit()
    return Response(status_code=204)


# Stats, audit, sample data


@router.get("/stats")
def stats(_: Me, db: Db):
    def scalar(expr, model, *where):
        return select(func.coalesce(expr, 0)).select_from(model).where(*where).scalar_subquery()

    models = [User, Business, Group, Member, Invoice, Payment, Expense, Reminder]
    samples = [scalar(func.count(), m, m.is_sample) for m in models[2:]]
    row = db.execute(
        select(
            *(scalar(func.count(), m) for m in models),
            scalar(func.sum(Payment.amount), Payment),
            scalar(func.sum(Invoice.amount - Invoice.paid_amount), Invoice, UNPAID),
            *samples,
        )
    ).one()
    values = [int(v) for v in row]
    out = {m.__tablename__: values[i] for i, m in enumerate(models)}
    return {**out, "collected": values[8], "outstanding": values[9], "sampleRows": sum(values[10:])}


@router.get("/audit")
def list_audit(_: Me, db: Db, limit: Limit = 50, offset: Offset = 0):
    rows, total = page(db, select(AuditLog).order_by(AuditLog.at.desc(), AuditLog.id), limit, offset)
    items = [
        {
            "id": a.id,
            "at": stamp(a.at),
            "admin": a.admin,
            "action": a.action,
            "resource": a.resource,
            "resourceId": a.resource_id,
            "details": a.details,
        }
        for a in (r[0] for r in rows)
    ]
    return {"items": items, "total": total}


@router.post("/sample-data")
def create_sample(me: Me, db: Db):
    created = seed_demo(db)
    audit(db, me, "create", "sample-data", details={"created": created})
    db.commit()
    return {"created": created}


@router.delete("/sample-data")
def delete_sample(me: Me, db: Db):
    deleted = clear_sample(db, select(Business.id))
    audit(db, me, "delete", "sample-data", details={"deleted": deleted})
    db.commit()
    return {"deleted": deleted}


# Resources


class Resource(StrEnum):
    users = "users"
    businesses = "businesses"
    groups = "groups"
    members = "members"
    invoices = "invoices"
    payments = "payments"
    expenses = "expenses"
    reminders = "reminders"


@dataclass
class Spec:
    model: Any
    select: Callable[[], Select]
    out: Callable[[Any], dict]
    search: list
    parents: list
    patch: type[s.AdminPatch]
    sorts: dict = field(default_factory=dict)

    def columns(self) -> dict:
        own = {s.to_camel(c.name): c for c in self.model.__table__.columns if c.name not in HIDDEN}
        return {**own, **self.sorts}


HIDDEN = {"clerk_id", "idempotency_key", "billed_through"}
OWNER = {"ownerName": User.name}
PLACE = {**OWNER, "businessName": Business.name}
PERSON = {**PLACE, "memberName": Member.name}


def is_admin():
    same = exists().where(or_(Admin.user_id == User.id, Admin.username == func.lower(User.email))).correlate(User)
    return same.label("is_admin")


def user_rows():
    businesses = count_of(Business, Business.owner_id == User.id)
    members = (
        select(func.count())
        .select_from(Member)
        .join(Business, Business.id == Member.business_id)
        .where(Business.owner_id == User.id)
        .correlate(User)
        .scalar_subquery()
    )
    return select(User, is_admin(), businesses.label("business_count"), members.label("member_count"))


def with_owner(stmt: Select) -> Select:
    return stmt.join(User, User.id == Business.owner_id)


def of_business(stmt: Select, model) -> Select:
    stmt = stmt.add_columns(Business.name.label("business_name"), User.id.label("owner_id"), User.name.label("owner_name"))
    return with_owner(stmt.join(Business, Business.id == model.business_id))


def of_member(model) -> Select:
    stmt = select(model, Member.name.label("member_name"), Business.id.label("business_id"))
    stmt = stmt.add_columns(Business.name.label("business_name"), User.id.label("owner_id"), User.name.label("owner_name"))
    stmt = stmt.join(Member, Member.id == model.member_id).join(Business, Business.id == Member.business_id)
    return with_owner(stmt)


def extra(r, *names: str) -> dict:
    return {s.to_camel(n): getattr(r, n) for n in names}


def common(row) -> dict:
    return {"isSample": row.is_sample, "createdAt": stamp(row.created_at)}


ABOVE = ("business_name", "owner_id", "owner_name")
ABOVE_MEMBER = ("member_name", "business_id", *ABOVE)


def reminder_row(r) -> dict:
    m = r[0]
    return {"id": m.id, "memberId": m.member_id, "channel": m.channel, "message": m.message}


SPECS: dict[str, Spec] = {
    "users": Spec(
        User,
        user_rows,
        lambda r: {
            **user_out(r[0]),
            "active": r[0].active,
            "isAdmin": r.is_admin,
            **extra(r, "business_count", "member_count"),
        },
        [User.name, User.phone, User.email, User.city],
        [User.id],
        s.AdminUser,
    ),
    "businesses": Spec(
        Business,
        lambda: with_owner(
            business_select().add_columns(User.name.label("owner_name"), User.phone.label("owner_phone"))
        ),
        lambda r: {
            **business_out(*r[:4]),
            "ownerId": r[0].owner_id,
            **extra(r, "owner_name", "owner_phone"),
        },
        [Business.name, Business.category, User.name, User.phone],
        [Business.owner_id, Business.id],
        s.AdminBusiness,
        OWNER,
    ),
    "groups": Spec(
        Group,
        lambda: of_business(group_select(), Group),
        lambda r: {**group_out(*r[:2]), **common(r[0]), **extra(r, *ABOVE)},
        [Group.name, Group.timing, Business.name, User.name],
        [Group.business_id, Business.owner_id, Group.id],
        s.AdminGroup,
        PLACE,
    ),
    "members": Spec(
        Member,
        lambda: of_business(member_select(), Member),
        lambda r: {**member_out(*r[:3]), **common(r[0]), **extra(r, *ABOVE)},
        [Member.name, Member.phone, Business.name, User.name],
        [Member.business_id, Member.group_id, Business.owner_id, Member.id],
        s.AdminMember,
        {**PLACE, "groupName": Group.name},
    ),
    "invoices": Spec(
        Invoice,
        lambda: of_member(Invoice),
        lambda r: {**invoice_out(r[0]), **common(r[0]), **extra(r, *ABOVE_MEMBER)},
        [Member.name, Invoice.period, Business.name, User.name],
        [Invoice.member_id, Member.business_id, Member.group_id, Business.owner_id],
        s.AdminInvoice,
        PERSON,
    ),
    "payments": Spec(
        Payment,
        lambda: of_member(Payment),
        lambda r: {**payment_out(r[0], r.member_name), **common(r[0]), **extra(r, *ABOVE_MEMBER)},
        [Member.name, Payment.method, Payment.note, Business.name, User.name],
        [Payment.member_id, Member.business_id, Member.group_id, Business.owner_id],
        s.AdminPayment,
        PERSON,
    ),
    "expenses": Spec(
        Expense,
        lambda: of_business(select(Expense), Expense),
        lambda r: {**expense_out(r[0]), **common(r[0]), **extra(r, *ABOVE)},
        [Expense.spent_on, Expense.notes, Business.name, User.name],
        [Expense.business_id, Business.owner_id],
        s.AdminExpense,
        PLACE,
    ),
    "reminders": Spec(
        Reminder,
        lambda: of_member(Reminder),
        lambda r: {**reminder_row(r), **common(r[0]), **extra(r, *ABOVE_MEMBER)},
        [Member.name, Reminder.message, Business.name, User.name],
        [Reminder.member_id, Member.business_id, Member.group_id, Business.owner_id],
        s.AdminReminder,
        PERSON,
    ),
}


def cascade_counts(db: Session, name: str, ids: list[Id]) -> dict[str, int]:
    """What deleting these rows removes, themselves included."""
    spec = SPECS[name]
    where: dict[str, Any] = {name: spec.model.id.in_(ids)}
    if name in ("users", "businesses"):
        owned = select(Business.id).where((Business.owner_id if name == "users" else Business.id).in_(ids))
        where["businesses"] = Business.id.in_(owned)
        where["groups"] = Group.business_id.in_(owned)
        where["members"] = Member.business_id.in_(owned)
        where["expenses"] = Expense.business_id.in_(owned)
    if "members" in where:
        members = select(Member.id).where(where["members"])
        for child in (Invoice, Payment, Reminder):
            where[child.__tablename__] = child.member_id.in_(members)
    counts = [
        select(func.count()).select_from(SPECS[k].model).where(w).scalar_subquery().label(k) for k, w in where.items()
    ]
    row = db.execute(select(*counts)).one()
    return {k: int(v) for k, v in zip(where, row) if v}


def lock_rows(db: Session, name: str, ids: list[Id]) -> list[Id]:
    """Locks the rows (and, for money, their member first, like the owner API does)."""
    model = SPECS[name].model
    if name in ("payments", "invoices"):
        lock_members(db, select(model.member_id).where(model.id.in_(ids)))
    return list(db.scalars(select(model.id).where(model.id.in_(ids)).order_by(model.id).with_for_update()))


def delete_rows(db: Session, admin: Admin, name: str, ids: list[Id], action: str) -> dict[str, int]:
    found = lock_rows(db, name, ids)
    if not found:
        return {}
    deleted = cascade_counts(db, name, found)
    if name == "payments":
        undo_allocations(db, found)
    model = SPECS[name].model
    db.execute(delete(model).where(model.id.in_(found)).execution_options(synchronize_session=False))
    if action == "delete":
        audit(db, admin, action, name, found[0], {"deleted": deleted})
    else:
        audit(db, admin, action, name, None, {"deleted": deleted, "ids": [str(i) for i in found]})
    db.commit()
    return deleted


def get_item(db: Session, name: str, rid: Id) -> dict:
    spec = SPECS[name]
    return spec.out(one(db, spec.select().where(spec.model.id == rid), "Row"))


@router.get("/{resource}")
def list_rows(
    resource: Resource,
    _: Me,
    db: Db,
    q: Q = None,
    limit: Limit = 50,
    offset: Offset = 0,
    sort: str = "-createdAt",
    parentId: Id | None = None,
):
    spec = SPECS[resource]
    column = spec.columns().get(sort.removeprefix("-"))
    if column is None:
        raise invalid("sort: unknown field")
    order = column.desc().nulls_last() if sort.startswith("-") else column.asc().nulls_last()
    stmt = spec.select().order_by(order, spec.model.id)
    if q:
        stmt = stmt.where(or_(*(find(cast(c, String), q) for c in spec.search)))
    if parentId:
        stmt = stmt.where(or_(*(c == parentId for c in spec.parents)))
    rows, total = page(db, stmt, limit, offset)
    return {"items": [spec.out(r) for r in rows], "total": total}


@router.get("/{resource}/{rid}")
def get_row(resource: Resource, rid: Id, _: Me, db: Db):
    return {"item": get_item(db, resource, rid), "deletes": cascade_counts(db, resource, [rid])}


@router.patch("/{resource}/{rid}")
def patch_row(resource: Resource, rid: Id, body: dict, me: Me, db: Db):
    spec = SPECS[resource]
    try:
        changes = TypeAdapter(spec.patch).validate_python(body).changes()
    except ValidationError as exc:
        raise invalid("; ".join(readable(e) for e in exc.errors()[:3])) from None
    if not lock_rows(db, resource, [rid]):
        raise not_found("Row not found")
    row = db.get(spec.model, rid)
    before = {k: getattr(row, k) for k in changes}
    changes = {k: v for k, v in changes.items() if v != before[k]}
    if changes:
        apply(row, changes)
        after_patch(db, resource, row, changes)
        details = {s.to_camel(k): {"from": before[k], "to": v} for k, v in changes.items()}
        audit(db, me, "update", resource, rid, plain(details))
        db.flush()
    item = get_item(db, resource, rid)
    db.commit()
    return item


def after_patch(db: Session, name: str, row, changes: dict) -> None:
    """Keeps the money consistent after an edit."""
    if name == "members":
        with db.no_autoflush:
            own_group_id(db, row.business_id, changes.get("group_id"))
        if "monthly_fee" in changes:
            change_fee(db, row)
    elif name == "invoices" and "amount" in changes:
        if row.amount < row.paid_amount:
            raise AppError(409, "conflict", "The amount can't be less than what was already paid.")
        fully_paid = row.amount and row.paid_amount == row.amount
        row.paid_on = (row.paid_on or row.due_on) if fully_paid else None
    elif name == "payments" and "amount" in changes:
        db.flush()
        undo_allocations(db, [row.id])
        db.expire_all()
        allocate(db, row)
    elif name == "payments" and "paid_on" in changes:
        paid = select(PaymentAllocation.invoice_id).where(PaymentAllocation.payment_id == row.id)
        db.execute(
            update(Invoice)
            .where(Invoice.id.in_(paid), Invoice.paid_amount == Invoice.amount)
            .values(paid_on=row.paid_on)
            .execution_options(synchronize_session=False)
        )


def plain(value):
    """JSON-safe copy for the audit log."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    return value if value is None or isinstance(value, (bool, int, str)) else str(value)


@router.delete("/{resource}/{rid}")
def delete_row(resource: Resource, rid: Id, me: Me, db: Db):
    deleted = delete_rows(db, me, resource, [rid], "delete")
    if not deleted:
        raise not_found("Row not found")
    return {"deleted": deleted}


@router.post("/{resource}/bulk-delete")
def bulk_delete(resource: Resource, body: s.BulkIn, me: Me, db: Db):
    return {"deleted": delete_rows(db, me, resource, body.ids, "bulk-delete")}
