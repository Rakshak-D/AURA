"""Set a new password for an account, from the computer AURA runs on.

    python scripts/reset_password.py            lists the accounts
    python scripts/reset_password.py NAME       asks for a new password

Browsers that are signed in have to sign in again, at the latest within half an hour.
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.auth import hash_password  # noqa: E402
from backend.app.database import SessionLocal, session_scope  # noqa: E402
from backend.app.models.sql_models import User  # noqa: E402


def reset(identifier: str, password: str) -> bool:
    if len(password) < 8:
        raise ValueError("The password needs at least 8 characters")
    with session_scope(SessionLocal) as db:
        user = db.query(User).filter_by(login_identifier=identifier.strip().lower()).first()
        if user is None:
            return False
        user.password_hash = hash_password(password)
    return True


def main() -> int:
    if len(sys.argv) != 2:
        with session_scope(SessionLocal) as db:
            names = [name for (name,) in db.query(User.login_identifier).filter(User.login_identifier.isnot(None))]
        print("Accounts: " + (", ".join(names) or "none yet") + "\nUse: python scripts/reset_password.py NAME")
        return 0
    password = getpass.getpass("New password (at least 8 characters): ")
    if password != getpass.getpass("Again: "):
        print("Those are not the same. Nothing was changed.")
        return 1
    try:
        found = reset(sys.argv[1], password)
    except ValueError as problem:
        print(f"{problem}. Nothing was changed.")
        return 1
    print("The password is changed." if found else "There is no account with that name.")
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
