"""In-memory ObjectStore used by the tests (no MinIO or Docker needed)."""

from __future__ import annotations

from typing import Iterator

from app.services.storage import StorageError


class FakeObjectStore:
    """Dict-backed implementation of the ObjectStore protocol with call counters."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_calls = 0
        self.fail_after_puts: int | None = None  # simulate a storage outage

    def put(self, key: str, data: bytes) -> None:
        if self.fail_after_puts is not None and self.put_calls >= self.fail_after_puts:
            raise StorageError("simulated outage")
        self.put_calls += 1
        self.objects[key] = bytes(data)

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError as exc:
            raise StorageError(f"missing {key}") from exc

    def remove(self, key: str) -> None:
        self.objects.pop(key, None)

    def exists(self, key: str) -> bool:
        return key in self.objects

    def list_keys(self) -> Iterator[str]:
        yield from list(self.objects)
