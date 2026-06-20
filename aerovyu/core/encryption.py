import os
import base64
from pathlib import Path
from typing import Dict
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from aerovyu.core.exceptions import ConfigurationError


class DataVault:
    def __init__(self, key_path: Path):
        """Initializes the DataVault, loading or generating a 32-byte AES-256 key."""
        self.key_path = key_path
        self._load_or_generate_key()

    def _load_or_generate_key(self) -> None:
        """Loads AES key from file or generates a new 32-byte key if not present."""
        if self.key_path.exists():
            try:
                with open(self.key_path, "rb") as f:
                    self._key = f.read()

                # If key is stored in base64, decode it
                if len(self._key) != 32:
                    try:
                        self._key = base64.b64decode(self._key)
                    except Exception:
                        pass

                if len(self._key) != 32:
                    raise ConfigurationError(
                        f"Vault key file exists but is not 32 bytes: length={len(self._key)}"
                    )
            except Exception as e:
                raise ConfigurationError(f"Failed to load vault key: {e}")
        else:
            try:
                # Generate a cryptographically strong 256-bit (32-byte) key
                self._key = AESGCM.generate_key(bit_length=256)
                self.key_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.key_path, "wb") as f:
                    f.write(self._key)
            except Exception as e:
                raise ConfigurationError(f"Failed to generate vault key: {e}")

    def encrypt(self, plaintext: str) -> Dict[str, str]:
        """Encrypts plaintext string using AES-256-GCM.

        Returns:
            Dict containing base64 encoded ciphertext and nonce.
        """
        if not isinstance(plaintext, str):
            raise TypeError("Plaintext must be a string.")

        try:
            aesgcm = AESGCM(self._key)
            # Generate standard 12-byte IV for GCM
            nonce = os.urandom(12)
            ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)

            return {
                "ciphertext": base64.b64encode(ciphertext).decode("utf-8"),
                "nonce": base64.b64encode(nonce).decode("utf-8"),
            }
        except Exception as e:
            raise ValueError(f"AES-256-GCM encryption failed: {e}")

    def decrypt(self, encrypted_data: Dict[str, str]) -> str:
        """Decrypts a base64 encoded payload using AES-256-GCM.

        Returns:
            Decrypted plaintext UTF-8 string.
        """
        if not isinstance(encrypted_data, dict):
            raise TypeError("Encrypted data must be a dictionary.")
        if "ciphertext" not in encrypted_data or "nonce" not in encrypted_data:
            raise ValueError("Encrypted data must contain 'ciphertext' and 'nonce' keys.")

        try:
            aesgcm = AESGCM(self._key)
            ciphertext = base64.b64decode(encrypted_data["ciphertext"])
            nonce = base64.b64decode(encrypted_data["nonce"])
            decrypted = aesgcm.decrypt(nonce, ciphertext, None)

            return decrypted.decode("utf-8")
        except Exception as e:
            raise ValueError(f"AES-256-GCM decryption failed: {e}")
