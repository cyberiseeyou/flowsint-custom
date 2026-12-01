"""Reset a Flowsint user's password.

Reads the new password from stdin (never from argv, files, or env), hashes
it with Flowsint's own hasher, and updates the profiles table.

Usage (inside the flowsint-api container, which has the deps + DATABASE_URL):
    docker exec -i flowsint-api-dev python /app/flowsint-api/reset_pw.py \
        < /path/to/password-on-stdin
"""

import os
import sys

from sqlalchemy import create_engine, text

from flowsint_core.core.auth import get_password_hash

EMAIL = "mathewconder3@gmail.com"


def main() -> int:
    password = sys.stdin.read().strip()
    if not password:
        print("no password provided on stdin", file=sys.stderr)
        return 1

    hashed = get_password_hash(password)
    engine = create_engine(os.environ["DATABASE_URL"])
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "UPDATE profiles SET hashed_password = :h "
                "WHERE email = :e"
            ),
            {"h": hashed, "e": EMAIL},
        )
        print(f"rows updated: {result.rowcount}")
        return 0 if result.rowcount == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
