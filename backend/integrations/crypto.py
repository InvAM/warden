"""Encryption at rest for integration credentials (Fernet: AES-128-CBC + HMAC-SHA256).

Key material, in order of preference:
- `WARDEN_ENCRYPTION_KEY`: a Fernet key (32 url-safe base64 bytes) or any passphrase (hashed into one).
- otherwise a key derived from `DJANGO_SECRET_KEY` (rotating the secret key then requires re-entering
  the tokens, or listing the old secret in `WARDEN_ENCRYPTION_KEY_PREVIOUS`).

Rotation: put the new key in `WARDEN_ENCRYPTION_KEY`, the old one(s) in `WARDEN_ENCRYPTION_KEY_PREVIOUS`
(comma separated, also passphrases or a former DJANGO_SECRET_KEY), restart, run
`manage.py warden_rotate_secrets` and drop the previous keys.
"""

import base64
import binascii
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class DecryptionError(Exception):
    pass


def _fernet_key(material: str) -> bytes:
    material = material.strip()
    try:
        raw = base64.urlsafe_b64decode(material.encode())
        if len(raw) == 32 and len(material) == 44:
            return material.encode()
    except (binascii.Error, ValueError):
        pass
    digest = hashlib.sha256(b"warden-integrations:" + material.encode()).digest()
    return base64.urlsafe_b64encode(digest)


def _setting(name: str) -> str:
    value = getattr(settings, name, None)
    if value is None:
        value = os.environ.get(name, "")
    return str(value or "").strip()


def _keys() -> list[bytes]:
    primary = _setting("WARDEN_ENCRYPTION_KEY") or settings.SECRET_KEY
    previous = [p for p in _setting("WARDEN_ENCRYPTION_KEY_PREVIOUS").split(",") if p.strip()]
    keys = [_fernet_key(primary)] + [_fernet_key(p) for p in previous]
    if _setting("WARDEN_ENCRYPTION_KEY"):
        # Tokens stored before a dedicated key was configured were encrypted with the secret key.
        keys.append(_fernet_key(settings.SECRET_KEY))
    return list(dict.fromkeys(keys))


def _fernet() -> MultiFernet:
    return MultiFernet([Fernet(k) for k in _keys()])


def encrypt(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise DecryptionError("No se pudo descifrar la credencial (¿cambió la clave de cifrado?).") from exc


def rotate(token: str) -> str:
    """Re-encrypt `token` with the primary key (no-op for empty values)."""
    if not token:
        return ""
    try:
        return _fernet().rotate(token.encode()).decode()
    except InvalidToken as exc:
        raise DecryptionError("No se pudo descifrar la credencial.") from exc
