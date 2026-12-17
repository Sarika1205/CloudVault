"""Object storage access (MinIO / any S3-compatible server)."""

from __future__ import annotations

import io
import logging
from datetime import datetime
from typing import Iterator, Protocol

import urllib3
from minio import Minio
from minio.error import MinioException, S3Error

log = logging.getLogger(__name__)


class StorageError(Exception):
    """Raised for any object-store failure the caller may want to handle."""


class ObjectStore(Protocol):
    """The tiny interface the app needs; implemented by MinIO and by the test fake."""

    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...

    def remove(self, key: str) -> None: ...

    def exists(self, key: str) -> bool: ...

    def list_keys(self) -> Iterator[str]: ...

    def list_objects(self) -> Iterator[tuple[str, datetime | None, int]]: ...


def chunk_key(owner_id: int, chunk_id: int, key_version: int = 1) -> str:
    """Object key for a chunk.

    The key uses the database row id (never reused) instead of the content hash.
    That way, if a chunk row is deleted and the same content is uploaded again
    straight afterwards, the new row gets a *new* key and cannot collide with
    the object that the delete is still removing. Re-encrypted chunks (key version 2+) get a new
    key, so a crash during rotation can never leave a row pointing at bytes of another version.
    """
    base = f"chunks/{owner_id}/{chunk_id}"
    return base if key_version == 1 else f"{base}.v{key_version}"


def thumb_key(owner_id: int, version_id: int) -> str:
    """Object key of a sealed thumbnail."""
    return f"chunks/{owner_id}/thumbs/{version_id}"


#: Everything the network or the server can throw at us.
_ERRORS = (MinioException, urllib3.exceptions.HTTPError, OSError)


class MinioStore:
    """:class:`ObjectStore` backed by the official ``minio`` SDK."""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool = False,
                 region: str | None = None) -> None:
        http = urllib3.PoolManager(
            maxsize=16,
            timeout=urllib3.Timeout(connect=10, read=60),
            retries=urllib3.Retry(total=3, backoff_factor=0.4, status_forcelist=[500, 502, 503, 504]),
        )
        self._client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure,
                             region=region or None, http_client=http)
        self._bucket = bucket
        self._ready = False

    def ensure_bucket(self) -> None:
        """Create the bucket if it does not exist (idempotent)."""
        try:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
            self._ready = True
        except _ERRORS as exc:
            raise StorageError(f"cannot prepare bucket {self._bucket!r}: {exc}") from exc

    def _prepare(self) -> None:
        if not self._ready:
            self.ensure_bucket()

    def put(self, key: str, data: bytes) -> None:
        self._prepare()
        try:
            self._client.put_object(self._bucket, key, io.BytesIO(data), len(data))
        except _ERRORS as exc:
            raise StorageError(f"put {key} failed: {exc}") from exc

    def get(self, key: str) -> bytes:
        self._prepare()
        response = None
        try:
            response = self._client.get_object(self._bucket, key)
            return response.read()
        except _ERRORS as exc:
            raise StorageError(f"get {key} failed: {exc}") from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def remove(self, key: str) -> None:
        self._prepare()
        try:
            self._client.remove_object(self._bucket, key)
        except _ERRORS as exc:
            raise StorageError(f"remove {key} failed: {exc}") from exc

    def exists(self, key: str) -> bool:
        self._prepare()
        try:
            self._client.stat_object(self._bucket, key)
            return True
        except _ERRORS as exc:
            if isinstance(exc, S3Error) and exc.code in {"NoSuchKey", "NoSuchObject", "NotFound"}:
                return False
            raise StorageError(f"stat {key} failed: {exc}") from exc

    def list_keys(self) -> Iterator[str]:
        for key, _modified, _size in self.list_objects():
            yield key

    def list_objects(self) -> Iterator[tuple[str, datetime | None, int]]:
        """Yield ``(key, last_modified, size)`` for every object the app owns."""
        self._prepare()
        try:
            for obj in self._client.list_objects(self._bucket, prefix="chunks/", recursive=True):
                yield obj.object_name, obj.last_modified, obj.size or 0
        except _ERRORS as exc:
            raise StorageError(f"list failed: {exc}") from exc
