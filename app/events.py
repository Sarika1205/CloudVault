"""Realtime fan-out: one in-process broker feeding Server-Sent Events, plus folder presence.

The broker is deliberately in-process (the free deployment runs one instance). To run several web
instances, replace :meth:`Broker.publish` with a Redis or ``LISTEN/NOTIFY`` relay; nothing else
depends on how events travel. Events carry hints ("drive changed"), never file contents, and the
browser refetches through the normal, permission-checked API.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Iterable, Iterator

MAX_STREAMS_PER_USER = 6
PRESENCE_TTL = 45


class Broker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams: dict[int, list[queue.Queue]] = {}
        self._presence: dict[int, dict[int, tuple[str, float]]] = {}  # folder -> user -> (name, seen)

    def publish(self, user_ids: Iterable[int | None], kind: str, **data) -> None:
        message = json.dumps({"type": kind, **data})
        with self._lock:
            for user_id in set(user_ids):
                for stream in self._streams.get(user_id or 0, ()):
                    try:
                        stream.put_nowait(message)
                    except queue.Full:
                        pass  # the client refetches everything when it reconnects

    def subscribe(self, user_id: int) -> queue.Queue:
        stream: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            streams = self._streams.setdefault(user_id, [])
            while len(streams) >= MAX_STREAMS_PER_USER:
                try:
                    streams.pop(0).put_nowait(None)  # tell the oldest tab to go away
                except queue.Full:
                    pass  # it ends by itself at its deadline
            streams.append(stream)
        return stream

    def unsubscribe(self, user_id: int, stream: queue.Queue) -> None:
        with self._lock:
            streams = self._streams.get(user_id, [])
            if stream in streams:
                streams.remove(stream)
            if not streams:
                self._streams.pop(user_id, None)

    def stream(self, user_id: int, max_seconds: float = 100, heartbeat: float = 20) -> Iterator[str]:
        """Yield SSE frames. Ends after ``max_seconds`` (proxies cut long requests); EventSource reconnects."""
        stream = self.subscribe(user_id)
        deadline = time.monotonic() + max_seconds
        try:
            yield "retry: 1500\nevent: hello\ndata: {}\n\n"
            while time.monotonic() < deadline:
                try:
                    message = stream.get(timeout=min(heartbeat, max(deadline - time.monotonic(), 0.05)))
                except queue.Empty:
                    yield ": ping\n\n"
                    continue
                if message is None:
                    return
                yield f"data: {message}\n\n"
        finally:
            self.unsubscribe(user_id, stream)

    def online(self) -> int:
        with self._lock:
            return len(self._streams)

    def see(self, folder_id: int, user_id: int, name: str) -> list[dict]:
        """Record that a user is looking at a folder; return everyone who is there now."""
        now = time.monotonic()
        with self._lock:
            for people in self._presence.values():
                people.pop(user_id, None)
            people = self._presence.setdefault(folder_id, {})
            people[user_id] = (name, now)
            for empty in [f for f, p in self._presence.items() if not p]:
                del self._presence[empty]
            for gone in [u for u, (_, seen) in people.items() if now - seen > PRESENCE_TTL]:
                del people[gone]
            return [{"id": u, "name": n} for u, (n, _) in people.items()]
