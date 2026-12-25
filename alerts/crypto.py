"""Email encryption, hashing and tokens for Shared Skies Alerts.

* Email addresses are stored encrypted with Fernet (AES-128-CBC with an
  HMAC-SHA256 tag, from the `cryptography` package). The key comes from
  EMAIL_ENCRYPTION_KEY; make one with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
* Duplicate sign-ups are found by a peppered SHA-256 hash of the normalized
  address, so the database never has to decrypt anything to look one up.
  Client IPs (for the sign-up rate limit) are stored only as a hash made with
  the same pepper and a different prefix. The pepper comes from
  EMAIL_HASH_PEPPER and must never change once there are subscribers, or
  duplicates stop matching.
* Tokens for the confirm and unsubscribe links are 32 random bytes
  (secrets.token_urlsafe, 43 URL-safe characters).

Secrets are read from the environment on every call, through
`alerts.config.env`, and never printed. `cryptography` is imported only when
an address is actually encrypted or decrypted, which keeps the web service's
import light.
"""
from __future__ import annotations

import hashlib
import secrets
from functools import lru_cache

from . import config as C

_IP_PREFIX = "ip:"


class NotConfigured(RuntimeError):
    """EMAIL_ENCRYPTION_KEY or EMAIL_HASH_PEPPER is missing or unusable."""


def configured() -> bool:
    """True when both secrets the sign-up flow needs are set and the encryption key is a usable
    Fernet key. (A bad key must stop every sign-up up front: found later, it would stop only new
    addresses, and that difference would tell who is already subscribed.)"""
    if not C.env("EMAIL_HASH_PEPPER"):
        return False
    try:
        _fernet()
    except NotConfigured:
        return False
    return True


# ── Encryption ───────────────────────────────────────────────────────────────
@lru_cache(maxsize=4)
def _fernet_for(key: str):
    from cryptography.fernet import Fernet    # lazy: only sign-ups and the hourly job need it
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError):
        # Never echo the key itself.
        raise NotConfigured("EMAIL_ENCRYPTION_KEY is not a valid Fernet key "
                            "(32 url-safe base64-encoded bytes)") from None


def _fernet():
    key = C.env("EMAIL_ENCRYPTION_KEY")
    if not key:
        raise NotConfigured("EMAIL_ENCRYPTION_KEY is not set; email addresses cannot be "
                            "encrypted or decrypted")
    return _fernet_for(key)


def encrypt_email(email: str) -> str:
    """The address encrypted with EMAIL_ENCRYPTION_KEY, as ASCII text. The
    address is stored as typed (surrounding spaces removed); duplicates are
    matched with `email_hash`, which normalizes it."""
    return _fernet().encrypt(email.strip().encode("utf-8")).decode("ascii")


def decrypt_email(token: str) -> str:
    """The address back from `encrypt_email`. Raises ValueError if the token
    was made with another key or was changed."""
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError):
        raise ValueError("could not decrypt a stored email address "
                         "(wrong EMAIL_ENCRYPTION_KEY, or the value was changed)") from None


# ── Hashes ───────────────────────────────────────────────────────────────────
GMAIL_DOMAINS = ("gmail.com", "googlemail.com")


def normalize_email(email: str) -> str:
    """One form for every spelling of an inbox, for duplicate checks (the address is stored and written
    to as typed): surrounding spaces removed, lower case, without a tag ("name+news@" is "name@"),
    and at Gmail without dots ("na.me@" is "name@"). Otherwise one inbox could be signed up, and sent
    sign-up emails, under any number of spellings."""
    email = (email or "").strip().lower()
    local, at, domain = email.rpartition("@")
    if not at:
        return email
    local = local.split("+", 1)[0] or local                  # an address that starts with "+" stays whole
    if domain in GMAIL_DOMAINS:
        local, domain = local.replace(".", "") or local, GMAIL_DOMAINS[0]
    return f"{local}@{domain}"


def _pepper() -> str:
    pepper = C.env("EMAIL_HASH_PEPPER")
    if not pepper:
        raise NotConfigured("EMAIL_HASH_PEPPER is not set; emails and IPs cannot be hashed")
    return pepper


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def email_hash(email: str) -> str:
    """Hex SHA-256 of the pepper followed by the normalized address."""
    return _sha256_hex(_pepper() + normalize_email(email))


def former_email_hash(email: str) -> str:
    """email_hash as it was until December 24, 2026, when a tag and Gmail's dots still counted. A row
    stored before then is found by it when its owner types the same address again (api.py)."""
    return _sha256_hex(_pepper() + (email or "").strip().lower())


def ip_hash(ip: str) -> str:
    """Hex SHA-256 of the pepper, the prefix "ip:" and the IP. The prefix keeps
    an IP hash from ever equalling an email hash."""
    return _sha256_hex(_pepper() + _IP_PREFIX + (ip or "").strip())


# ── Tokens ───────────────────────────────────────────────────────────────────
def new_token() -> str:
    """A fresh confirm or unsubscribe token: 43 URL-safe characters."""
    return secrets.token_urlsafe(32)
