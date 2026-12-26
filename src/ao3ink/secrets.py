"""AO3 password storage in the system keychain (macOS Keychain, Linux Secret Service)."""
from __future__ import annotations

SERVICE = "ao3ink"

try:
    import keyring
    from keyring.errors import KeyringError
except Exception:  # pragma: no cover - keyring missing entirely
    keyring = None
    KeyringError = Exception


def store_name() -> str:
    """Name of the password store in use, or "" when there is none."""
    if keyring is None:
        return ""
    ring = keyring.get_keyring()
    return ring.name if ring.priority > 0 else ""


def get_password(username: str) -> str | None:
    if not username or keyring is None:
        return None
    try:
        return keyring.get_password(SERVICE, username)
    except KeyringError:
        return None


def set_password(username: str, password: str) -> bool:
    """Return False when no keychain is available; the caller then keeps it in memory."""
    if keyring is None:
        return False
    try:
        keyring.set_password(SERVICE, username, password)
        return True
    except KeyringError:
        return False


def delete_password(username: str) -> None:
    if keyring is None:
        return
    try:
        keyring.delete_password(SERVICE, username)
    except Exception:
        pass
