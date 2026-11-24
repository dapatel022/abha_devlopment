import re

import pytest
from cryptography.fernet import Fernet

from app.config import get_settings
from app.security import crypto, verhoeff


@pytest.fixture
def rotate(monkeypatch):
    """Swap the cached settings' keys for the duration of one test."""
    settings = get_settings()

    def _set(**values):
        for name, value in values.items():
            monkeypatch.setattr(settings, name, value)

    return _set


def test_digest_is_deterministic_and_keyed():
    a = crypto.lookup_digest("91234567890123", purpose="abha")
    assert a == crypto.lookup_digest("91234567890123", purpose="abha")
    assert re.fullmatch(r"[0-9a-f]{64}", a)
    assert a != crypto.lookup_digest("91234567890123", purpose="phone")


def test_digest_changes_with_the_key(rotate):
    before = crypto.lookup_digest("9876543210", purpose="phone")
    rotate(PII_HMAC_KEY="b" * 64)
    assert crypto.lookup_digest("9876543210", purpose="phone") != before


def test_digest_refuses_empty():
    with pytest.raises(ValueError):
        crypto.lookup_digest("", purpose="abha")


def test_encrypt_is_not_deterministic_but_round_trips():
    a, b = crypto.encrypt("91234567890123"), crypto.encrypt("91234567890123")
    assert a != b
    assert crypto.decrypt(a) == "91234567890123"


def test_decrypt_with_wrong_key_raises(rotate):
    token = crypto.encrypt("secret")
    rotate(PII_ENCRYPTION_KEY=Fernet.generate_key().decode())
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(token)


def test_previous_key_still_reads_during_rotation(rotate):
    old_key = get_settings().PII_ENCRYPTION_KEY
    token = crypto.encrypt("91234567890123")
    rotate(PII_ENCRYPTION_KEY=Fernet.generate_key().decode(), PII_ENCRYPTION_KEY_PREVIOUS=old_key)
    assert crypto.decrypt(token) == "91234567890123"
    rotate(PII_ENCRYPTION_KEY_PREVIOUS=None)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(token)


def test_writes_always_use_the_current_key(rotate):
    old_key = get_settings().PII_ENCRYPTION_KEY
    new_key = Fernet.generate_key().decode()
    rotate(PII_ENCRYPTION_KEY=new_key, PII_ENCRYPTION_KEY_PREVIOUS=old_key)
    token = crypto.encrypt("x")
    assert Fernet(new_key.encode()).decrypt(token.encode()) == b"x"


def test_lookup_digests_returns_current_then_previous(rotate):
    old = get_settings().PII_HMAC_KEY
    old_digest = crypto.lookup_digest("9876543210", purpose="phone")
    rotate(PII_HMAC_KEY="c" * 64, PII_HMAC_KEY_PREVIOUS=old)
    digests = crypto.lookup_digests("9876543210", purpose="phone")
    assert digests == [crypto.lookup_digest("9876543210", purpose="phone"), old_digest]
    rotate(PII_HMAC_KEY_PREVIOUS=None)
    assert crypto.lookup_digests("9876543210", purpose="phone") == [digests[0]]


def test_masks():
    assert crypto.mask_abha("91234567890123") == "XXXX-XXXX-XX-0123"
    assert crypto.mask_phone("9876543210") == "******3210"
    assert crypto.mask_phone("") == "******"


def test_subject_ref_is_scope_specific():
    ref = crypto.subject_ref("member-1", "patient-1")
    assert re.fullmatch(r"sr_[0-9a-f]{32}", ref)
    assert ref != crypto.subject_ref("member-2", "patient-1")
    assert ref == crypto.subject_ref("member-1", "patient-1")


def test_key_fingerprint_is_12_hex_and_differs_per_key():
    a, b = crypto.key_fingerprint("a" * 64), crypto.key_fingerprint("b" * 64)
    assert re.fullmatch(r"kf_[0-9a-f]{12}", a) and a != b


def test_hash_api_key_is_sha256_hex():
    assert re.fullmatch(r"[0-9a-f]{64}", crypto.hash_api_key("onk_example"))


def test_verhoeff_accepts_valid_and_rejects_single_digit_errors():
    payload = "9123456789012"
    number = payload + verhoeff.check_digit(payload)
    assert len(number) == verhoeff.ABHA_DIGIT_LENGTH and verhoeff.is_valid(number)
    for i in range(len(number)):
        for d in "0123456789":
            if d != number[i]:
                assert not verhoeff.is_valid(number[:i] + d + number[i + 1:])


def test_normalise_strips_separators_and_rejects_non_ascii_digits():
    assert verhoeff.normalise("91-2345-6789-0123") == "91234567890123"
    assert verhoeff.normalise("91 2345 6789 0123") == "91234567890123"
    assert verhoeff.normalise("९१२३") == ""
    assert verhoeff.is_valid("९१२३") is False


def test_describe_separates_length_from_checksum():
    assert verhoeff.describe("123")[2] == "Expected 14 digits, found 3"
    assert verhoeff.describe("")[2] == "No digits found"
