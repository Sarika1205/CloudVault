"""Rabin rolling hash and chunker behaviour."""

import io

from app.services import rabin
from app.services.chunking import ChunkerParams, iter_chunks, split_bytes
from tests.conftest import random_bytes


def test_rolling_fingerprint_equals_direct_fingerprint():
    """The O(1) slide update gives the same value as hashing the 48-byte window from scratch."""
    data = random_bytes(3000, seed=1)
    w = rabin.WINDOW_SIZE
    fp = rabin.fingerprint(data[:w])
    for i in range(w, len(data)):
        t = fp ^ rabin._OUT[data[i - w]]
        fp = (((t & rabin._LOW_MASK) << 8) | data[i]) ^ rabin._MOD[t >> rabin._SHIFT]
        assert fp == rabin.fingerprint(data[i - w + 1 : i + 1])


def test_boundaries_are_deterministic_and_respect_limits():
    data = random_bytes(6 * 1024 * 1024, seed=2)
    first = [len(c) for c in split_bytes(data)]
    second = [len(c) for c in split_bytes(data)]
    assert first == second
    assert sum(first) == len(data)
    assert all(size <= rabin.MAX_CHUNK_SIZE for size in first)
    assert all(size >= rabin.MIN_CHUNK_SIZE for size in first[:-1])  # only the tail may be short


def test_streaming_and_in_memory_chunkers_agree():
    data = random_bytes(3 * 1024 * 1024, seed=3)
    streamed = [c.data for c in iter_chunks(io.BytesIO(data), read_size=100_000)]
    assert streamed == split_bytes(data)


def test_inserting_bytes_at_start_changes_only_nearby_chunks():
    data = random_bytes(8 * 1024 * 1024, seed=4)
    before = split_bytes(data)
    after = split_bytes(b"INSERTED-BYTES-" * 7 + data)
    shared = set(before) & set(after)
    changed_before = [c for c in before if c not in shared]
    assert len(before) >= 4
    assert len(changed_before) <= 2  # only the chunk(s) around the insertion point
    assert len(shared) >= len(before) - 2


def test_average_chunk_size_on_20mb_of_random_data():
    data = random_bytes(20 * 1024 * 1024, seed=5)
    sizes = [len(c) for c in split_bytes(data)][:-1]  # drop the artificial tail
    average = sum(sizes) / len(sizes)
    expected = ChunkerParams().expected_size  # 256 KiB + 2**20 = 1.25 MiB
    assert 0.4 * expected < average < 2.5 * expected, (average, expected, len(sizes))


def test_native_and_python_chunkers_cut_identically():
    """The C twin must never change a boundary: old and new uploads have to deduplicate together."""
    import pytest

    if rabin._native is None:
        pytest.skip("native library not built")
    for seed, (low, high, bits) in enumerate([(1024, 16384, 12), (256 * 1024, 10 * 1024 * 1024, 20), (64, 4096, 8)]):
        data = random_bytes(600_000, seed) + bytes(50_000) + random_bytes(1000, seed)
        for cut in (0, 1, 47, 48, 1023, 1024, 5000, len(data)):
            piece = data[:cut]
            expected = rabin.find_boundary_py(piece, low, high, bits)
            assert rabin.find_boundary(piece, low, high, bits) == expected
            assert rabin.find_boundary(bytearray(piece), low, high, bits) == expected
