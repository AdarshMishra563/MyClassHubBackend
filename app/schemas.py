"""Request bodies. camelCase in JSON, snake_case in Python."""

import re
import uuid
from datetime import date, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from .config import MIN_PASSWORD
from .dates import today

_controls = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_email = re.compile(r"^[^@\s<>\"',;:]+@[^@\s<>\"',;:]+\.[^@\s<>\"',;:.]{2,}$")


def clean(value: str) -> str:
    if _controls.search(value):
        raise ValueError("contains characters that can't be used")
    return value


def phone_e164(value: str) -> str:
    digits = re.sub(r"[\s().\-]", "", value)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if not digits.startswith("+"):
        if not digits.isascii() or not digits.isdigit():
            raise ValueError("is not a valid phone number")
        if len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) == 10:
            digits = "+91" + digits
        elif len(digits) == 12 and digits.startswith("91"):
            digits = "+" + digits
        else:
            raise ValueError("is not a valid phone number")
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", digits) or (digits.startswith("+91") and len(digits) != 13):
        raise ValueError("is not a valid phone number")
    return digits


def email_ok(value: str) -> str:
    if not _email.match(value):
        raise ValueError("is not a valid email")
    return value


def sensible_date(value: date) -> date:
    if not date(2000, 1, 1) <= value <= today() + timedelta(days=366):
        raise ValueError("is out of range")
    return value


def not_future(value: date) -> date:
    if not date(2000, 1, 1) <= value <= today() + timedelta(days=1):
        raise ValueError("can't be in the future")
    return value


def text(min_len: int, max_len: int):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=min_len, max_length=max_len),
        AfterValidator(clean),
    ]


def blank_is_none(value):
    return None if isinstance(value, str) and not value.strip() else value


Name = text(1, 80)
Timing = text(0, 80)
Phone = Annotated[str, StringConstraints(max_length=24), AfterValidator(phone_e164)]
Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254), AfterValidator(clean), AfterValidator(email_ok)]
OptEmail = Annotated[Email | None, BeforeValidator(blank_is_none)]
OptCity = Annotated[text(1, 80) | None, BeforeValidator(blank_is_none)]
OptCategory = Annotated[text(1, 60) | None, BeforeValidator(blank_is_none)]
OptNote = Annotated[text(1, 300) | None, BeforeValidator(blank_is_none)]
OptNotes = Annotated[text(1, 500) | None, BeforeValidator(blank_is_none)]
Money = Annotated[int, Field(ge=0, le=10_000_000)]
Paid = Annotated[int, Field(gt=0, le=10_000_000)]
JoinDate = Annotated[date, AfterValidator(sensible_date)]
PastDate = Annotated[date, AfterValidator(not_future)]
AnyDate = Annotated[date, AfterValidator(sensible_date)]
Method = Literal["cash", "upi", "card", "bank"]
Channel = Literal["whatsapp", "sms"]
Password = Annotated[str, StringConstraints(min_length=MIN_PASSWORD, max_length=200)]


class In(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


CLEARABLE = {"group_id", "note", "notes", "category", "city", "email"}


class Patch(In):
    def changes(self) -> dict:
        """Only fields that were sent; null is kept only where the column can be cleared."""
        sent = self.model_dump(exclude_unset=True)
        return {k: v for k, v in sent.items() if v is not None or k in CLEARABLE}


class MePatch(Patch):
    name: Name | None = None
    phone: Phone | None = None
    city: OptCity = None
    email: OptEmail = None


class BusinessIn(In):
    name: Name
    category: OptCategory = None


class BusinessPatch(Patch):
    name: Name | None = None
    category: OptCategory = None


class GroupIn(In):
    name: Name
    timing: Timing = ""
    monthly_fee: Money


class GroupPatch(Patch):
    name: Name | None = None
    timing: Timing | None = None
    monthly_fee: Money | None = None


class ProfileIn(In):
    name: Name
    phone: Phone
    city: OptCity = None
    email: OptEmail = None
    business: BusinessIn
    group: GroupIn | None = None
    with_sample_data: bool


class MemberIn(In):
    name: Name
    phone: Phone
    group_id: uuid.UUID | None = None
    monthly_fee: Money
    joined_on: JoinDate | None = None


class MemberPatch(Patch):
    name: Name | None = None
    phone: Phone | None = None
    group_id: uuid.UUID | None = None
    monthly_fee: Money | None = None
    joined_on: JoinDate | None = None


class PaymentIn(In):
    amount: Paid
    method: Method
    note: OptNote = None
    paid_on: PastDate | None = None
    idempotency_key: text(1, 100)


class ReminderPreviewIn(In):
    channel: Channel


class ReminderIn(In):
    channel: Channel
    message: text(1, 1000)


class ExpenseIn(In):
    spent_on: text(1, 120)
    amount: Money
    date: AnyDate
    notes: OptNotes = None


class ExpensePatch(Patch):
    spent_on: text(1, 120) | None = None
    amount: Money | None = None
    date: AnyDate | None = None
    notes: OptNotes = None


# Admin


class LoginIn(In):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254), AfterValidator(clean)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class PasswordIn(In):
    current: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    new: Password


class AdminIn(In):
    email: Email
    name: Name | None = None
    temporary_password: Password | None = None


class AdminEdit(Patch):
    active: bool | None = None
    name: Annotated[text(1, 80) | None, BeforeValidator(blank_is_none)] = None


class BulkIn(In):
    ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=200)]


class AdminPatch(Patch):
    model_config = ConfigDict(extra="forbid")


class AdminUser(AdminPatch):
    name: Name | None = None
    active: bool | None = None


class AdminBusiness(AdminPatch):
    name: Name | None = None
    category: OptCategory = None


class AdminGroup(AdminPatch):
    name: Name | None = None
    timing: Timing | None = None
    monthly_fee: Money | None = None


class AdminMember(AdminPatch):
    name: Name | None = None
    phone: Phone | None = None
    group_id: uuid.UUID | None = None
    monthly_fee: Money | None = None
    joined_on: JoinDate | None = None


class AdminInvoice(AdminPatch):
    amount: Money | None = None
    due_on: AnyDate | None = None


class AdminPayment(AdminPatch):
    amount: Paid | None = None
    method: Method | None = None
    note: OptNote = None
    paid_on: PastDate | None = None


class AdminExpense(AdminPatch):
    spent_on: text(1, 120) | None = None
    amount: Money | None = None
    date: AnyDate | None = None
    notes: OptNotes = None


class AdminReminder(AdminPatch):
    message: text(1, 1000) | None = None
