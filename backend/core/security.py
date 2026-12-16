"""Argon2id for new passwords. Read historical Passlib bcrypt hashes only."""

import bcrypt
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError

_passwords = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return _passwords.hash(password)


def is_legacy_hash(value: str) -> bool:
    return value.startswith(("$2a$", "$2b$", "$2y$"))


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not hashed_password:
        return False
    try:
        if is_legacy_hash(hashed_password):
            # Passlib used bcrypt's 72-byte limit, including for multibyte text.
            return bcrypt.checkpw(
                plain_password.encode("utf-8")[:72], hashed_password.encode("ascii")
            )
        return _passwords.verify(plain_password, hashed_password)
    except (ValueError, TypeError, PwdlibError):
        return False
