"""Encrypted thumbnails: images stay unreadable to anyone without the viewing passphrase.

The passphrase lives in the SKYGLOW_VIEW_KEY secret and, on the web page, only in the viewer's own browser.
Format: b"SKG1" + 12-byte nonce + AES-256-GCM(ciphertext || tag), with b"SKG1" as associated data. The key is
PBKDF2-HMAC-SHA256(passphrase, salt, 600 000 iterations); the salt is public and tied to the repository, so the
page can derive the same key with WebCrypto.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os

MAGIC = b"SKG1"
ITERATIONS = 600_000
CHECK_PLAINTEXT = b"skyglow-view-key-ok"
ENV = "SKYGLOW_VIEW_KEY"

_cache: dict[tuple[str, bytes], bytes] = {}


def salt_for(repo: str | None = None) -> bytes:
    return b"skyglow-tw:" + (repo or os.environ.get("GITHUB_REPOSITORY") or "local").encode("utf-8")


def derive_key(passphrase: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    k = (passphrase, salt)
    if k not in _cache:
        _cache[k] = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations, dklen=32)
    return _cache[k]


def view_key(repo: str | None = None) -> bytes | None:
    """The derived key when SKYGLOW_VIEW_KEY is set; None means: keep no images at all."""
    passphrase = os.environ.get(ENV, "").strip()
    if len(passphrase) < 8:
        return None
    return derive_key(passphrase, salt_for(repo))


def encrypt(key: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, MAGIC)


def decrypt(key: bytes, blob: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if blob[:4] != MAGIC:
        raise ValueError("not an encrypted skyglow blob")
    return AESGCM(key).decrypt(blob[4:16], blob[16:], MAGIC)


def key_check(key: bytes) -> str:
    return base64.b64encode(encrypt(key, CHECK_PLAINTEXT)).decode("ascii")


def thumbnail(image: bytes, width: int = 480, quality: int = 70) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(image)) as im:
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True)
        return out.getvalue()


def b64(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def unb64(text: str | None) -> bytes | None:
    return None if not text else base64.b64decode(text)
