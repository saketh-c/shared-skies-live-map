"""Email encryption, hashes and tokens (alerts/crypto.py)."""
import re

import pytest
from cryptography.fernet import Fernet

from alerts import crypto


@pytest.fixture
def keys(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", key)
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "test-pepper-not-a-secret")
    return key


def test_encrypt_round_trip_and_not_plain(keys):
    token = crypto.encrypt_email("  Someone@Example.org ")
    assert "someone" not in token.lower() and "example" not in token.lower()
    assert crypto.decrypt_email(token) == "Someone@Example.org"      # stored as typed, spaces removed


def test_encryption_is_randomized(keys):
    assert crypto.encrypt_email("a@example.org") != crypto.encrypt_email("a@example.org")


def test_missing_key_raises_a_clear_error(monkeypatch):
    monkeypatch.delenv("EMAIL_ENCRYPTION_KEY", raising=False)
    with pytest.raises(crypto.NotConfigured, match="EMAIL_ENCRYPTION_KEY is not set"):
        crypto.encrypt_email("a@example.org")
    with pytest.raises(crypto.NotConfigured):
        crypto.decrypt_email("anything")


def test_bad_key_is_reported_without_echoing_it(monkeypatch):
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", "not-a-real-fernet-key-SECRETVALUE")
    with pytest.raises(crypto.NotConfigured) as info:
        crypto.encrypt_email("a@example.org")
    assert "SECRETVALUE" not in str(info.value)


def test_decrypt_with_another_key_fails(keys, monkeypatch):
    token = crypto.encrypt_email("a@example.org")
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(ValueError, match="could not decrypt"):
        crypto.decrypt_email(token)


def test_normalize_email():
    assert crypto.normalize_email("  Name.Last@Example.COM \n") == "name.last@example.com"
    assert crypto.normalize_email("") == ""
    assert crypto.normalize_email(None) == ""


@pytest.mark.parametrize("typed, inbox", [
    ("name+news@example.org", "name@example.org"),              # a tag: the same inbox
    ("name+a+b@example.org", "name@example.org"),
    ("First.Last+x@Gmail.com", "firstlast@gmail.com"),           # Gmail ignores dots
    ("f.i.r.s.t.last@googlemail.com", "firstlast@gmail.com"),    # Gmail's other domain
    ("first.last@outlook.com", "first.last@outlook.com"),        # elsewhere a dot makes another address
    ("+tag@example.org", "+tag@example.org"),                    # nothing before the +: left whole
    ("+a@gmail.com", "+a@gmail.com"),
    ("no-at-sign", "no-at-sign"),
])
def test_every_spelling_of_an_inbox_counts_as_one(typed, inbox):
    """Otherwise the sign-up form could fill one person's inbox under any number of spellings."""
    assert crypto.normalize_email(typed) == inbox
    assert crypto.normalize_email(inbox) == inbox


def test_email_hash_is_peppered_sha256_of_the_normalized_address(keys, monkeypatch):
    import hashlib
    h = crypto.email_hash(" Name@Example.ORG ")
    assert h == hashlib.sha256(("test-pepper-not-a-secret" + "name@example.org").encode()).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", h)
    assert crypto.email_hash("name@example.org") == h                 # same person, same hash
    assert crypto.email_hash("other@example.org") != h
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "another-pepper")
    assert crypto.email_hash("name@example.org") != h                 # the pepper matters


def test_ip_hash_uses_a_different_prefix(keys):
    assert re.fullmatch(r"[0-9a-f]{64}", crypto.ip_hash("203.0.113.7"))
    assert crypto.ip_hash("203.0.113.7") == crypto.ip_hash(" 203.0.113.7 ")
    assert crypto.ip_hash("203.0.113.7") != crypto.ip_hash("203.0.113.8")
    # The same text hashed as an email and as an IP never collides.
    assert crypto.ip_hash("a@b.co") != crypto.email_hash("a@b.co")


def test_hashes_need_the_pepper(monkeypatch):
    monkeypatch.delenv("EMAIL_HASH_PEPPER", raising=False)
    with pytest.raises(crypto.NotConfigured, match="EMAIL_HASH_PEPPER"):
        crypto.email_hash("a@example.org")
    with pytest.raises(crypto.NotConfigured):
        crypto.ip_hash("203.0.113.7")


def test_configured(monkeypatch, keys):
    assert crypto.configured()
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "  ")
    assert not crypto.configured()
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "test-pepper-not-a-secret")
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", "not-a-fernet-key")         # set, but unusable
    assert not crypto.configured()
    monkeypatch.delenv("EMAIL_ENCRYPTION_KEY")
    assert not crypto.configured()


def test_new_token_is_url_safe_and_unique():
    tokens = {crypto.new_token() for _ in range(200)}
    assert len(tokens) == 200
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", t) for t in tokens)
