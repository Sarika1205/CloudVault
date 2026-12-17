"""AES-256-GCM chunk encryption."""

import base64
import os

import pytest

from app.services import crypto


def _key():
    return crypto.derive_user_key(bytes(range(32)), os.urandom(32))


def test_round_trip():
    key, plaintext = _key(), os.urandom(100_000)
    blob = crypto.encrypt_chunk(key, plaintext, b"aad")
    assert blob != plaintext and len(blob) == len(plaintext) + crypto.OVERHEAD
    assert crypto.decrypt_chunk(key, blob, b"aad") == plaintext


def test_tampered_ciphertext_raises():
    key = _key()
    blob = bytearray(crypto.encrypt_chunk(key, b"secret chunk", b"aad"))
    blob[-1] ^= 0x01
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_chunk(key, bytes(blob), b"aad")


def test_wrong_key_or_aad_fails():
    key = _key()
    blob = crypto.encrypt_chunk(key, b"data", b"aad")
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_chunk(_key(), blob, b"aad")
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_chunk(key, blob, b"other")


def test_same_chunk_encrypted_twice_uses_different_nonces():
    key = _key()
    a = crypto.encrypt_chunk(key, b"same plaintext", b"x")
    b = crypto.encrypt_chunk(key, b"same plaintext", b"x")
    assert a[: crypto.NONCE_SIZE] != b[: crypto.NONCE_SIZE]
    assert a != b


def test_user_keys_differ_and_master_key_is_validated():
    master = bytes(range(32))
    assert crypto.derive_user_key(master, b"a" * 32) != crypto.derive_user_key(master, b"b" * 32)
    assert crypto.load_master_key(base64.b64encode(master).decode()) == master
    with pytest.raises(crypto.CryptoError):
        crypto.load_master_key(base64.b64encode(b"short").decode())
    with pytest.raises(crypto.CryptoError):
        crypto.load_master_key("not base64!!")
