"""Tests for SecretCipher symmetric encryption."""

import pytest

from zeekrmate.security import DecryptionError, SecretCipher


def test_encrypt_decrypt_roundtrip():
    cipher = SecretCipher("super-secret-encryption-key")
    token = cipher.encrypt_str("my-zeekr-password")
    assert token != "my-zeekr-password"
    assert cipher.decrypt_str(token) == "my-zeekr-password"


def test_encrypt_decrypt_json_roundtrip():
    cipher = SecretCipher("another-strong-key")
    payload = {"hmac_access_key": "abc", "vin_iv": "123456"}
    token = cipher.encrypt_json(payload)
    assert cipher.decrypt_json(token) == payload


def test_decrypt_with_wrong_key_raises():
    c1 = SecretCipher("key-one")
    c2 = SecretCipher("key-two")
    token = c1.encrypt_str("secret")
    with pytest.raises(DecryptionError):
        c2.decrypt_str(token)


def test_empty_key_rejected():
    with pytest.raises(ValueError):
        SecretCipher("")
