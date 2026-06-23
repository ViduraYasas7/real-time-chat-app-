import base64
import os
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_cipher = None

def _get_cipher() -> Fernet:
    global _cipher
    if _cipher is not None:
        return _cipher
        
    secret_key_str = os.getenv("SECRET_KEY", "vortex-fallback-secret-key-1234567890")
    # PBKDF2 to derive a standard 32-byte key from the SECRET_KEY string
    salt = b"vortex_salt_123"  # Fixed salt is acceptable for configuration/secret storage
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    derived_key = base64.urlsafe_b64encode(kdf.derive(secret_key_str.encode()))
    _cipher = Fernet(derived_key)
    return _cipher

def encrypt_secret(plain_text: str) -> str:
    """Encrypt a plain text secret using symmetric Fernet encryption."""
    if not plain_text:
        return ""
    cipher = _get_cipher()
    return cipher.encrypt(plain_text.encode("utf-8")).decode("utf-8")

def decrypt_secret(cipher_text: str) -> str:
    """Decrypt an encrypted cipher text secret using symmetric Fernet encryption."""
    if not cipher_text:
        return ""
    cipher = _get_cipher()
    return cipher.decrypt(cipher_text.encode("utf-8")).decode("utf-8")
