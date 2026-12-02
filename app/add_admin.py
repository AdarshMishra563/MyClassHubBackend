"""Adds an admin: python -m app.add_admin <email> [--must-change]. Asks for the password without showing it."""

import argparse
import getpass
import sys

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import MIN_PASSWORD
from .db import engine
from .models import Admin
from .schemas import Email
from .security import hasher


def main() -> int:
    parser = argparse.ArgumentParser(prog="add_admin")
    parser.add_argument("email")
    parser.add_argument("--must-change", action="store_true", help="ask for a new password at the first login")
    args = parser.parse_args()
    try:
        email = TypeAdapter(Email).validate_python(args.email).lower()
    except ValidationError:
        print("That is not a valid email.")
        return 1
    password = getpass.getpass(f"Password for {email} (at least {MIN_PASSWORD} characters): ")
    if not MIN_PASSWORD <= len(password) <= 200:
        print(f"The password needs {MIN_PASSWORD} to 200 characters.")
        return 1
    if getpass.getpass("Again: ") != password:
        print("The passwords don't match.")
        return 1
    with Session(engine) as db:
        db.add(Admin(username=email, password_hash=hasher.hash(password), must_change_password=args.must_change))
        try:
            db.commit()
        except IntegrityError:
            print("This email is already an admin.")
            return 1
    print(f"{email} is now an admin.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
