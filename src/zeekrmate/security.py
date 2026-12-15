"""Symmetric encryption helpers for Zeekr credentials and session persistence."""

from __future__ import annotations

import base64
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_SALT = b"zeekrmate-v1-salt"


class DecryptionError(Exception):
    """Raised when ciphertext cannot be decrypted with the active ENCRYPTION_KEY."""


class SecretCipher:
    """Fernet cipher deriving a key from ENCRYPTION_KEY using PBKDF2-HMAC-SHA256."""

    def __init__(self, encryption_key: str) -> None:
        if not encryption_key:
            raise ValueError("ENCRYPTION_KEY must not be empty")
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_SALT,
            iterations=480_000,
        )
        derived = base64.urlsafe_b64encode(kdf.derive(encryption_key.encode("utf-8")))
        self._fernet = Fernet(derived)

    def encrypt_str(self, plaintext: str) -> str:
        """Encrypt a UTF-8 string and return a token string."""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt_str(self, token: str) -> str:
        """Decrypt a Fernet token string back to UTF-8 plaintext."""
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise DecryptionError("Failed to decrypt secret value") from exc

    def encrypt_json(self, payload: dict[str, Any]) -> str:
        """Serialize and encrypt a JSON-compatible dictionary."""
        return self.encrypt_str(json.dumps(payload, separators=(",", ":"), sort_keys=True))

    def decrypt_json(self, token: str) -> dict[str, Any]:
        """Decrypt and deserialize a JSON dictionary."""
        raw = self.decrypt_str(token)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise DecryptionError("Decrypted payload is not a JSON object")
        return data
