"""Security helpers: encryption, signatures and secret redaction."""

from __future__ import annotations

import pytest

from utils import security


def test_encrypt_decrypt_roundtrip():
    secret = "https://sub.example.com/sub/AbCdEf-SECRET-LINK"
    token = security.encrypt(secret)
    assert token != secret
    # The ciphertext must not leak the plaintext.
    assert "SECRET-LINK" not in token
    assert security.decrypt(token) == secret


def test_decrypt_garbage_raises_value_error():
    with pytest.raises(ValueError):
        security.decrypt("definitely-not-a-fernet-token")


def test_decrypt_empty_returns_empty():
    assert security.decrypt("") == ""


def test_signature_roundtrip_and_tampering():
    payload = '{"order":"abc","amount":50000}'
    signature = security.sign_payload(payload, "s3cret")
    assert security.verify_signature(payload, signature, "s3cret") is True
    assert security.verify_signature(payload + " ", signature, "s3cret") is False
    assert security.verify_signature(payload, signature, "other") is False
    assert security.verify_signature(payload, "", "s3cret") is False
    assert security.verify_signature(payload, signature, "") is False


def test_mask_secret_hides_the_middle():
    masked = security.mask_secret("pg_key_37bb3bb3-8eb2-47dc-bc43")
    assert masked.startswith("pg_k")
    assert "37bb3bb3" not in masked
    assert security.mask_secret(None) == "<empty>"
    assert security.mask_secret("ab") == "***"


def test_safe_error_never_leaks_credentials():
    exc = RuntimeError("request failed Authorization: Bearer abc.pg_key_37bb3bb3")
    message = security.safe_error(exc)
    assert "pg_key_37bb3bb3" not in message
    assert "withheld" in message

    plain = security.safe_error(ValueError("volume must be positive"))
    assert "volume must be positive" in plain


def test_random_username_is_lowercase_and_bounded():
    name = security.random_username("pg", 12)
    assert name.startswith("pg")
    assert len(name) == 2 + 12
    assert name == name.lower()
    assert name.isalnum()


def test_constant_time_equals():
    assert security.constant_time_equals("abc", "abc") is True
    assert security.constant_time_equals("abc", "abd") is False
