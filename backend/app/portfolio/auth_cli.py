from getpass import getpass

from sqlalchemy import delete
from sqlalchemy.orm import Session
from app.config import Settings
from app.db import make_engine
from app.portfolio.auth import password_hash
from app.portfolio.models import LocalAuth, LocalSession


def main():
    first = getpass("Local portfolio password (12–256 characters): ")
    if first != getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    try: encoded = password_hash(first)
    except ValueError: raise SystemExit("Password must contain 12–256 characters.") from None
    engine = make_engine(Settings())
    try:
        with Session(engine) as s, s.begin():
            row = s.get(LocalAuth, 1, with_for_update=True)
            if row:
                row.password_hash, row.failures, row.locked_until = encoded, 0, None
            else:
                s.add(LocalAuth(id=1, password_hash=encoded, failures=0))
            s.execute(delete(LocalSession))
    finally: engine.dispose()
    print("Local portfolio password configured. Existing sessions revoked.")


if __name__ == "__main__":
    main()
