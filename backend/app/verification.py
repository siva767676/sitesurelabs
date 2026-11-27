"""One-time codes that prove a visitor controls the e-mail address they type into the enquiry form.

Flow: the form asks for a code (POST /api/email-verification/request), the code is e-mailed, the visitor types it back
(POST /api/email-verification/verify) and receives a single-use token for that address. POST /api/enquiries refuses a
submission without a valid token for the same address, so the check cannot be skipped by calling the API directly.

Only salted hashes are stored: the code and the token never sit in the database in the clear.
"""

import hashlib
import hmac
import secrets

from .config import Settings

CODE_LENGTH = 6


def new_code() -> str:
    return f"{secrets.randbelow(10**CODE_LENGTH):0{CODE_LENGTH}d}"


def new_challenge_id() -> str:
    return secrets.token_hex(16)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_code(challenge_id: str, code: str, settings: Settings) -> str:
    return hmac.new(settings.ip_hash_salt.encode(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
