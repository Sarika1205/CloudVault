"""Empirically measure the Rabin chunker's average chunk size on random data.

Usage: python scripts/measure_chunk_sizes.py [megabytes=128] [seed=1]
"""
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.services.chunking import ChunkerParams, split_bytes  # noqa: E402

mib = int(sys.argv[1]) if len(sys.argv) > 1 else 128
seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
params = ChunkerParams()
data = random.Random(seed).randbytes(mib * 1024 * 1024)
start = time.time()
sizes = [len(c) for c in split_bytes(data, params)][:-1]  # last chunk is cut by end-of-data, not by content
elapsed = time.time() - start
print(f"data: {mib} MiB random (seed {seed}); chunks (excluding tail): {len(sizes)}")
print(f"expected mean (min + 2^bits): {params.expected_size} B = {params.expected_size / 2**20:.3f} MiB")
print(f"measured mean: {statistics.mean(sizes):.0f} B = {statistics.mean(sizes) / 2**20:.3f} MiB")
print(f"min {min(sizes)} B, max {max(sizes)} B, median {statistics.median(sizes):.0f} B")
print(f"forced cuts at max size: {sum(s == params.max_size for s in sizes)}")
print(f"throughput: {mib / elapsed:.1f} MiB/s ({elapsed:.1f} s)")
