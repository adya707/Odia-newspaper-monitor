"""Create a user from the command line: python scripts/create_user.py <username> <password> [--admin]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.auth import create_user  # noqa: E402
from core.db import init_db  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    init_db()
    create_user(sys.argv[1], sys.argv[2], is_admin="--admin" in sys.argv)
    print("created", sys.argv[1])
