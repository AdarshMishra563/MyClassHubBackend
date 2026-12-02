"""Tables. Money is whole rupees. Every foreign key cascades or sets null, so deletes are one statement."""

import datetime as dt
import uuid

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {dt.datetime: DateTime(timezone=True)}


def fk(target: str, ondelete: str = "CASCADE", **kw):
    return mapped_column(Uuid, ForeignKey(target, ondelete=ondelete), **kw)


def not_negative(column: str):
    return CheckConstraint(f"{column} >= 0", name=f"{column}_not_negative")


class Row:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(default=utcnow, server_default=func.now())


class Sample:
    is_sample: Mapped[bool] = mapped_column(default=False, server_default=false())


class User(Row, Base):
    __tablename__ = "users"
    clerk_id: Mapped[str | None] = mapped_column(String(64), unique=True)  # null only for the demo owner
    email: Mapped[str | None] = mapped_column(String(254))
    name: Mapped[str | None] = mapped_column(String(80))
    phone: Mapped[str | None] = mapped_column(String(16))
    city: Mapped[str | None] = mapped_column(String(80))
    profile_complete: Mapped[bool] = mapped_column(default=False, server_default=false())
    active: Mapped[bool] = mapped_column(default=True, server_default=true())


class Business(Row, Base):
    __tablename__ = "businesses"
    owner_id: Mapped[uuid.UUID] = fk("users.id", index=True)
    name: Mapped[str] = mapped_column(String(80))
    category: Mapped[str | None] = mapped_column(String(60))


class Group(Row, Sample, Base):
    __tablename__ = "groups"
    __table_args__ = (not_negative("monthly_fee"),)
    business_id: Mapped[uuid.UUID] = fk("businesses.id", index=True)
    name: Mapped[str] = mapped_column(String(80))
    timing: Mapped[str] = mapped_column(String(80), default="", server_default="")
    monthly_fee: Mapped[int]


class Member(Row, Sample, Base):
    __tablename__ = "members"
    __table_args__ = (not_negative("monthly_fee"),)
    business_id: Mapped[uuid.UUID] = fk("businesses.id", index=True)
    group_id: Mapped[uuid.UUID | None] = fk("groups.id", "SET NULL", index=True)
    name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str] = mapped_column(String(16))
    monthly_fee: Mapped[int]
    joined_on: Mapped[dt.date]
    # First day of the last month billed; the job continues from here, so a deleted invoice stays deleted.
    billed_through: Mapped[dt.date] = mapped_column(Date, index=True)


class Invoice(Row, Sample, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("member_id", "period"),
        not_negative("amount"),
        CheckConstraint("paid_amount >= 0 AND paid_amount <= amount", name="paid_amount_range"),
        CheckConstraint("period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="period_format"),
        Index("ix_invoices_unpaid", "member_id", postgresql_where=text("paid_amount < amount")),
        Index("ix_invoices_period", "period"),
        Index("ix_invoices_due_on", "due_on"),
    )
    member_id: Mapped[uuid.UUID] = fk("members.id")
    period: Mapped[str] = mapped_column(String(7))
    amount: Mapped[int]
    paid_amount: Mapped[int] = mapped_column(default=0, server_default="0")
    due_on: Mapped[dt.date]
    paid_on: Mapped[dt.date | None]


class Payment(Row, Sample, Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("member_id", "idempotency_key"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("method IN ('cash','upi','card','bank')", name="method"),
        Index("ix_payments_member_paid_on", "member_id", "paid_on"),
        Index("ix_payments_paid_on", "paid_on"),
    )
    member_id: Mapped[uuid.UUID] = fk("members.id")
    amount: Mapped[int]
    method: Mapped[str] = mapped_column(String(8))
    note: Mapped[str | None] = mapped_column(String(300))
    paid_on: Mapped[dt.date]
    idempotency_key: Mapped[str] = mapped_column(String(100))


class PaymentAllocation(Base):
    """Which invoices a payment paid, so a payment can be undone exactly."""

    __tablename__ = "payment_allocations"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)
    payment_id: Mapped[uuid.UUID] = fk("payments.id", primary_key=True)
    invoice_id: Mapped[uuid.UUID] = fk("invoices.id", primary_key=True, index=True)
    amount: Mapped[int]


class Expense(Row, Sample, Base):
    __tablename__ = "expenses"
    __table_args__ = (not_negative("amount"), Index("ix_expenses_business_date", "business_id", "date"))
    business_id: Mapped[uuid.UUID] = fk("businesses.id")
    spent_on: Mapped[str] = mapped_column(String(120))
    amount: Mapped[int]
    date: Mapped[dt.date]
    notes: Mapped[str | None] = mapped_column(String(500))


class Reminder(Row, Sample, Base):
    __tablename__ = "reminders"
    __table_args__ = (CheckConstraint("channel IN ('whatsapp','sms')", name="channel"),)
    member_id: Mapped[uuid.UUID] = fk("members.id", index=True)
    channel: Mapped[str] = mapped_column(String(8))
    message: Mapped[str] = mapped_column(String(1000))


class Admin(Row, Base):
    __tablename__ = "admins"
    __table_args__ = (CheckConstraint("username = lower(username)", name="username_lower"),)
    username: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str | None] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(200))
    must_change_password: Mapped[bool] = mapped_column(default=True, server_default=true())
    active: Mapped[bool] = mapped_column(default=True, server_default=true())
    user_id: Mapped[uuid.UUID | None] = fk("users.id", "SET NULL", index=True)  # the owner it was granted to
    last_login_at: Mapped[dt.datetime | None]


class AdminSession(Row, Base):
    __tablename__ = "admin_sessions"
    admin_id: Mapped[uuid.UUID] = fk("admins.id", index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[dt.datetime] = mapped_column(index=True)


class AdminLoginAttempt(Base):
    """Wrong tries per username (existing or not, so usernames can't be probed)."""

    __tablename__ = "admin_login_attempts"
    username: Mapped[str] = mapped_column(String(254), primary_key=True)
    failed: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[dt.datetime | None]
    updated_at: Mapped[dt.datetime] = mapped_column(default=utcnow, server_default=func.now(), index=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    at: Mapped[dt.datetime] = mapped_column(default=utcnow, server_default=func.now(), index=True)
    admin_id: Mapped[uuid.UUID | None] = fk("admins.id", "SET NULL", index=True)
    admin: Mapped[str] = mapped_column(String(254))
    action: Mapped[str] = mapped_column(String(40))
    resource: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
