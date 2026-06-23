"""
auth.py - Authentication helpers for the chat server.
Password hashing utilities and JWT-style token helpers.
"""
import secrets

import bcrypt


def hash_password(plain: str) -> str:
    """Hash a plain-text password using bcrypt."""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plain password against its bcrypt hash."""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def generate_token(length: int = 48) -> str:
    """Generate a cryptographically secure random session token."""
    return secrets.token_urlsafe(length)
