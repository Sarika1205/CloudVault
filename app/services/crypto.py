"""AES-256-GCM chunk encryption with per-user derived keys.

Design (see README.md, "How deduplication and encryption work"):

* A 32-byte *master key* comes from the environment (base64).
* Every user has a random 32-byte secret stored in the database.
* The user's chunk key is ``HKDF-SHA256(master_key, salt=user_secret)``. Neither
  the database alone nor the environment alone is enough to decrypt anything.
* Each chunk is encrypted with a fresh random 12-byte nonce. The stored blob is
  ``nonce || ciphertext || 16-byte GCM tag``.
* The associated data (AAD) binds a blob to its identity, so a blob copied to
  another chunk's object key fails authentication.

Because keys differ per user, identical plaintext chunks from different users
produce unrelated ciphertexts, so deduplication is limited to a single user.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NONCE_SIZE = 12
TAG_SIZE = 16
KEY_SIZE = 32
#: Bytes added to every plaintext chunk when stored (nonce + tag).
OVERHEAD = NONCE_SIZE + TAG_SIZE
_HKDF_INFO = b"smart-cloud-storage/chunk-key/v1"


class CryptoError(Exception):
    """Raised when a key is invalid or a blob fails authentication."""


def load_master_key(value: str) -> bytes:
    """Decode a base64 string into the 32-byte master key."""
    try:
        key = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CryptoError("MASTER_KEY is not valid base64") from exc
    if len(key) != KEY_SIZE:
        raise CryptoError(f"MASTER_KEY must decode to {KEY_SIZE} bytes, got {len(key)}")
    return key


def generate_user_secret() -> bytes:
    """Return a fresh random per-user secret."""
    return os.urandom(KEY_SIZE)


def derive_user_key(master_key: bytes, user_secret: bytes) -> bytes:
    """Derive the 32-byte AES key for one user."""
    return HKDF(algorithm=hashes.SHA256(), length=KEY_SIZE, salt=user_secret, info=_HKDF_INFO).derive(master_key)


def encrypt_chunk(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    """Encrypt ``plaintext``; return ``nonce || ciphertext_with_tag``."""
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def decrypt_chunk(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    """Decrypt a blob from :func:`encrypt_chunk`; raise :class:`CryptoError` if it was altered."""
    if len(blob) < OVERHEAD:
        raise CryptoError("ciphertext too short")
    nonce, body = blob[:NONCE_SIZE], blob[NONCE_SIZE:]
    try:
        return AESGCM(key).decrypt(nonce, body, aad)
    except InvalidTag as exc:
        raise CryptoError("authentication failed: ciphertext or key is wrong") from exc


def chunk_aad(owner_id: int, digest: str) -> bytes:
    """Associated data for a chunk: its owner and plaintext hash."""
    return f"{owner_id}:{digest}".encode()


class KeyRing:
    """Versioned master keys.

    New data always uses ``current``; older versions stay readable until ``flask rotate-keys`` has
    re-encrypted everything. Small derived secrets (index text, thumbnails, link tokens, TOTP seeds)
    are *sealed*: one key-version byte followed by the usual ``nonce || ciphertext || tag`` blob.
    """

    def __init__(self, current: int, keys: dict[int, bytes]) -> None:
        if not all(1 <= version <= 255 for version in keys):
            raise CryptoError("key versions must be between 1 and 255")
        self.current = current
        self._keys = keys

    @classmethod
    def from_settings(cls, master: str, version: int = 1, previous: str = "") -> "KeyRing":
        """``previous`` looks like ``1:base64key,2:base64key``."""
        keys = {}
        for item in filter(None, (part.strip() for part in previous.split(","))):
            number, _, value = item.partition(":")
            keys[int(number)] = load_master_key(value)
        keys[version] = load_master_key(master)
        return cls(version, keys)

    def user_key(self, user_secret: bytes, version: int | None = None) -> bytes:
        version = self.current if version is None else version
        if version not in self._keys:
            raise CryptoError(f"master key version {version} is not configured")
        return derive_user_key(self._keys[version], user_secret)

    def seal(self, user_secret: bytes, plaintext: bytes, context: str) -> bytes:
        return bytes([self.current]) + encrypt_chunk(self.user_key(user_secret), plaintext, context.encode())

    def unseal(self, user_secret: bytes, blob: bytes, context: str) -> bytes:
        if not blob:
            raise CryptoError("empty sealed value")
        return decrypt_chunk(self.user_key(user_secret, blob[0]), blob[1:], context.encode())
