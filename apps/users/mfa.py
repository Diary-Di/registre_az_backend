import base64
import binascii
import hashlib
import hmac
import secrets
import struct
import time

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def nouveau_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _fernet():
    key = base64.urlsafe_b64encode(
        hashlib.sha256((settings.SECRET_KEY + ":registre-az-mfa").encode()).digest()
    )
    return Fernet(key)


def chiffrer_secret(secret):
    return _fernet().encrypt(secret.encode()).decode("ascii")


def dechiffrer_secret(secret_chiffre):
    try:
        return _fernet().decrypt(secret_chiffre.encode()).decode("ascii")
    except InvalidToken:
        return None


def code_valide(secret, code, instant=None):
    if not code or not code.isdigit() or len(code) != 6:
        return False
    try:
        cle = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    except (binascii.Error, ValueError, TypeError):
        return False
    compteur = int((instant if instant is not None else time.time()) // 30)
    for decalage in (-1, 0, 1):
        message = struct.pack(">Q", compteur + decalage)
        digest = hmac.new(cle, message, hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        valeur = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
        if hmac.compare_digest(f"{valeur % 1_000_000:06d}", code):
            return True
    return False
