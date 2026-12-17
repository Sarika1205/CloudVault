"""Rabin rolling fingerprint and content-defined boundary detection.

How the fingerprint works
-------------------------
Treat a window of ``W = 48`` bytes ``w0 (oldest) ... w47 (newest)`` as one long
polynomial over GF(2) (the field with two elements, where addition is XOR):

    F(x) = w0 * x^(8*47) + w1 * x^(8*46) + ... + w47      (each byte = 8 coefficients)

The fingerprint is ``F(x) mod P(x)`` where ``P`` is a fixed irreducible
polynomial of degree 53. The result always fits in 53 bits.

Sliding the window by one byte (drop ``w0``, append ``b``) is a constant-time
update:

    F'(x) = (F(x) - w0 * x^(8*47)) * x^8 + b          (mod P)

* Subtraction is XOR in GF(2), so ``F - w0*x^(8*47)`` is ``fp ^ OUT[w0]`` where
  ``OUT[w0] = (w0 * x^(8*47)) mod P`` is precomputed for all 256 byte values.
* Multiplying by ``x^8`` is a left shift by 8 bits. That can push the value past
  degree 52, so we reduce it. Write ``t = hi * x^45 + lo`` where ``hi`` is the
  top 8 of the 53 bits. Then ``t * x^8 = hi * x^53 + (lo << 8)`` and
  ``hi * x^53 mod P`` is another precomputed table ``MOD[hi]``.

So one slide is: ``t = fp ^ OUT[old]; fp = (((t & LOW45) << 8) | new) ^ MOD[t >> 45]``.

Because the fingerprint depends only on the last 48 bytes, the same content
produces the same fingerprint wherever it sits in a file. That is what makes
chunk boundaries "content defined" and survive insertions.

Boundary rule
-------------
After at least ``min_size`` bytes, cut when ``fp & MASK == 0`` (low 20 bits
zero by default, probability 2^-20 per byte for random data). If no cut is found
by ``max_size`` bytes the chunk is forced to end there.

Expected chunk size: the scan only starts at ``min_size`` so the average is
``min_size + 2^20`` bytes = 256 KiB + 1 MiB = 1.25 MiB (about 1.3 MB) for random
data; the 10 MB cap trims a negligible part of the geometric tail
(e^-9.75 ~ 6e-5 of chunks). See ``scripts/measure_chunk_sizes.py`` for the
empirical check.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

WINDOW_SIZE = 48
#: Irreducible polynomial of degree 53 over GF(2) (the one used by restic/LBFS style chunkers).
POLYNOMIAL = 0x3DA3358B4DC173
POLY_DEGREE = 53
MIN_CHUNK_SIZE = 256 * 1024
MAX_CHUNK_SIZE = 10 * 1024 * 1024
BOUNDARY_BITS = 20

_SHIFT = POLY_DEGREE - 8  # 45: position of the top byte of the fingerprint
_LOW_MASK = (1 << _SHIFT) - 1


def _degree(poly: int) -> int:
    return poly.bit_length() - 1


def _poly_mod(value: int, modulus: int) -> int:
    """Return ``value mod modulus`` for polynomials over GF(2) stored as ints."""
    mod_deg = _degree(modulus)
    while value.bit_length() - 1 >= mod_deg:
        value ^= modulus << (value.bit_length() - 1 - mod_deg)
    return value


def _build_tables() -> tuple[list[int], list[int]]:
    out_table = []
    mod_table = []
    # x^(8*(W-1)) mod P, computed by repeated multiplication by x^8.
    x_pow = 1
    for _ in range(WINDOW_SIZE - 1):
        x_pow = _poly_mod(x_pow << 8, POLYNOMIAL)
    for byte in range(256):
        out_table.append(_multiply_mod(byte, x_pow))
        mod_table.append(_poly_mod(byte << POLY_DEGREE, POLYNOMIAL))
    return out_table, mod_table


def _multiply_mod(a: int, b: int) -> int:
    """Carry-less multiply ``a * b`` then reduce modulo P."""
    result = 0
    while a:
        if a & 1:
            result ^= b
        a >>= 1
        b <<= 1
    return _poly_mod(result, POLYNOMIAL)


_OUT, _MOD = _build_tables()


def fingerprint(window: bytes) -> int:
    """Return the Rabin fingerprint of ``window`` (any length; the last 48 bytes matter when rolling)."""
    fp = 0
    for byte in window:
        fp = (((fp & _LOW_MASK) << 8) | byte) ^ _MOD[fp >> _SHIFT]
    return fp


def _load_native():
    """Load the optional C implementation (built by the Dockerfile); ``None`` means pure Python."""
    if os.environ.get("CLOUDVAULT_PURE_PYTHON") == "1":
        return None
    path = os.environ.get("RABIN_LIB") or str(Path(__file__).resolve().parent.parent / "native" / "librabin.so")
    try:
        func = ctypes.CDLL(path).cv_find_boundary
    except (OSError, AttributeError):
        return None
    func.restype = ctypes.c_size_t
    func.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int,
                     ctypes.c_void_p, ctypes.c_void_p]
    return func


_native = _load_native()
_OUT_C = (ctypes.c_uint64 * 256)(*_OUT)
_MOD_C = (ctypes.c_uint64 * 256)(*_MOD)


def find_boundary(
    data: bytes | bytearray,
    min_size: int = MIN_CHUNK_SIZE,
    max_size: int = MAX_CHUNK_SIZE,
    boundary_bits: int = BOUNDARY_BITS,
) -> int:
    """Length of the first chunk in ``data``; uses the C twin when available (identical result)."""
    n = len(data)
    if _native is None or min_size < WINDOW_SIZE or n == 0:
        return find_boundary_py(data, min_size, max_size, boundary_bits)
    if isinstance(data, bytearray):
        view = (ctypes.c_char * n).from_buffer(data)  # no copy
        address = ctypes.addressof(view)
    else:
        view = ctypes.c_char_p(data)
        address = ctypes.cast(view, ctypes.c_void_p)
    cut = _native(address, n, min_size, max_size, boundary_bits, _OUT_C, _MOD_C)
    del view  # release the buffer export so a bytearray can be resized again
    return cut


def find_boundary_py(
    data: bytes | bytearray,
    min_size: int = MIN_CHUNK_SIZE,
    max_size: int = MAX_CHUNK_SIZE,
    boundary_bits: int = BOUNDARY_BITS,
) -> int:
    """Return the length of the first chunk in ``data``.

    ``data`` must hold at least ``max_size`` bytes unless it is the end of the
    stream, otherwise a boundary beyond the end of the buffer would be missed.
    If no content boundary is found the chunk ends at ``max_size`` (or at the end
    of ``data`` when it is shorter).
    """
    n = len(data)
    if n <= min_size:
        return n
    mask = (1 << boundary_bits) - 1
    limit = min(n, max_size)
    out_table, mod_table = _OUT, _MOD
    low_mask, shift = _LOW_MASK, _SHIFT

    # Prime the window with the 48 bytes that end at position min_size.
    fp = 0
    for byte in data[min_size - WINDOW_SIZE : min_size]:
        fp = (((fp & low_mask) << 8) | byte) ^ mod_table[fp >> shift]
    if not fp & mask:
        return min_size

    # Roll one byte at a time; ``old`` is the byte leaving the 48-byte window.
    pos = min_size
    for new, old in zip(data[min_size:limit], data[min_size - WINDOW_SIZE : limit - WINDOW_SIZE]):
        t = fp ^ out_table[old]
        fp = (((t & low_mask) << 8) | new) ^ mod_table[t >> shift]
        pos += 1
        if not fp & mask:
            return pos
    return limit
