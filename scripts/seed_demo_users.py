"""Interactively seed one standard user and one approver account.

Run explicitly with ``python scripts/seed_demo_users.py`` after configuring the
database URL. Passwords are prompted without echo and are never command-line args.
"""

from __future__ import annotations

from getpass import getpass

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func, select

from coldchain_sentinel.api.security import hash_password
from coldchain_sentinel.database.config import get_database_url
from coldchain_sentinel.database.models import User
from coldchain_sentinel.database.session import session_scope


def _prompt_user(role: str) -> User:
    print(f"Create demo {role} account")
    full_name = input("Full name: ").strip()
    raw_email = input("Email: ").strip()
    try:
        email = str(TypeAdapter(EmailStr).validate_python(raw_email)).lower()
    except ValidationError:
        raise ValueError("Enter a valid email address.") from None
    password = getpass("Password (12–128 characters): ")
    confirmation = getpass("Confirm password: ")
    if not full_name or not email:
        raise ValueError("Full name and email are required.")
    if not 12 <= len(password) <= 128:
        raise ValueError("Password must be 12–128 characters.")
    if password != confirmation:
        raise ValueError("Passwords did not match.")
    return User(
        full_name=full_name,
        email=email,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )


def main() -> None:
    url = get_database_url()
    endpoint = f"{url.host}:{url.port or 5432}/{url.database}"
    print(f"Demo account target database: {endpoint}")
    if input('Type "CREATE DEMO USERS" to continue: ') != "CREATE DEMO USERS":
        raise SystemExit("Demo account seeding cancelled.")
    standard_user = _prompt_user("STANDARD_USER")
    approver = _prompt_user("APPROVER")
    if standard_user.email == approver.email:
        raise ValueError("Demo accounts must use different email addresses.")

    with session_scope() as session:
        for user in (standard_user, approver):
            existing = session.scalar(
                select(User.user_id).where(func.lower(User.email) == user.email)
            )
            if existing is not None:
                raise ValueError(f"An account already exists for {user.email}.")
        session.add_all((standard_user, approver))
    print("Created demo STANDARD_USER and APPROVER accounts.")


if __name__ == "__main__":
    main()
