"""Password hashing and user management."""
from __future__ import annotations

import bcrypt

from . import config
from .db import User, session_scope


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def check_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def authenticate(username: str, password: str) -> dict | None:
    with session_scope() as s:
        u = s.query(User).filter(User.username == username.strip().lower()).first()
        if u and u.is_active and check_password(password, u.password_hash):
            return {"id": u.id, "username": u.username, "full_name": u.full_name, "is_admin": u.is_admin}
    return None


def create_user(username: str, password: str, full_name: str = "", is_admin: bool = False) -> None:
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    with session_scope() as s:
        if s.query(User).filter(User.username == username.strip().lower()).first():
            raise ValueError("That username already exists.")
        s.add(User(username=username.strip().lower(), full_name=full_name, is_admin=is_admin,
                   password_hash=hash_password(password)))


def set_password(user_id: int, password: str) -> None:
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    with session_scope() as s:
        s.get(User, user_id).password_hash = hash_password(password)


def ensure_admin() -> None:
    """Create the first admin from ADMIN_USERNAME / ADMIN_PASSWORD when the user table is empty."""
    with session_scope() as s:
        if s.query(User).count() > 0:
            return
    if config.ADMIN_PASSWORD:
        create_user(config.ADMIN_USERNAME, config.ADMIN_PASSWORD, "Administrator", is_admin=True)
