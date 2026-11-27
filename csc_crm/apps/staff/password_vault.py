"""
Reversible (encrypted) copy of a staff member's login password.

Django's own password field is a one-way hash and can never be shown again.
The Edit Staff page (Admin / Manager only) needs to SHOW the current password
behind an eye icon, so a copy is kept here, encrypted with a key derived from
settings.SECRET_KEY.  If SECRET_KEY is ever changed, old copies can no longer
be read (the page then shows "not available" until a new password is saved).
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    key = base64.urlsafe_b64encode(
        hashlib.sha256(settings.SECRET_KEY.encode('utf-8')).digest()
    )
    return Fernet(key)


def encrypt_password(plain):
    """Return the encrypted text to store in Staff.password_copy."""
    if not plain:
        return ''
    return _fernet().encrypt(plain.encode('utf-8')).decode('ascii')


def decrypt_password(token):
    """Return the plain password, or '' when nothing is stored / unreadable."""
    if not token:
        return ''
    try:
        return _fernet().decrypt(token.encode('ascii')).decode('utf-8')
    except (InvalidToken, ValueError):
        return ''
