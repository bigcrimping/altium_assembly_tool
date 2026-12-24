"""live_events.py — Keeps the pages open on a browser-mode server in step, by Server-Sent Events.

Every page holds one stream open, which takes up one thread of the server. publish() only
puts the event in the queue of each stream, so whoever makes a change never waits for a
client; the thread of each stream writes to its client.
"""
from __future__ import annotations

import json
import queue
import select
import socket
import threading
from collections.abc import Iterator

MAX_CLIENTS = 16  # streams at a time, each holding a thread
HEARTBEAT = 10.0  # seconds between signs of life; app.js gives up after two and a half
_QUEUE_SIZE = 100  # events a client may be behind before its stream is dropped
_POLL = 1.0  # seconds within which a closed connection is noticed


def _message(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


class Client:
    """One open stream."""

    def __init__(self, name: str) -> None:
        self.name = name  # chosen by the page, to tell its own changes from others'
        self.queue: queue.Queue[str] = queue.Queue(_QUEUE_SIZE)
        self.dropped = False


class EventHub:
    def __init__(self, max_clients: int = MAX_CLIENTS, heartbeat: float = HEARTBEAT) -> None:
        self.max_clients = max_clients
        self._heartbeat = heartbeat
        self._clients: list[Client] = []
        self._lock = threading.Lock()

    @property
    def count(self) -> int:
        return len(self._clients)

    def connect(self, name: str, hello: dict) -> Client | None:
        """Add a stream, which starts with a "hello" event. None if there are too many. A
        page that connects again replaces its old stream, which may not be known to be
        dead yet."""
        client = Client(name)
        with self._lock:
            for old in [c for c in self._clients if c.name == name]:
                self._drop(old)
            if len(self._clients) >= self.max_clients:
                return None
            client.queue.put_nowait(_message("hello", hello))
            self._clients.append(client)
            self._send_count()
        return client

    def disconnect(self, client: Client) -> None:
        with self._lock:
            if client in self._clients:
                self._drop(client)
                self._send_count()

    def publish(self, event: str, data: dict) -> None:
        """Send an event to every page. Never blocks."""
        with self._lock:
            self._send(_message(event, data))

    def close(self) -> None:
        """End all streams."""
        with self._lock:
            for client in list(self._clients):
                self._drop(client)

    def _drop(self, client: Client) -> None:
        self._clients.remove(client)
        client.dropped = True

    def _send(self, message: str) -> None:
        before = len(self._clients)
        for client in list(self._clients):
            try:
                client.queue.put_nowait(message)
            except queue.Full:
                # Too slow, or gone: it catches up from scratch when it connects again
                self._drop(client)
        if len(self._clients) < before:
            self._send_count()

    def _send_count(self) -> None:
        self._send(_message("clients", {"count": len(self._clients)}))

    def stream(self, client: Client, connection: socket.socket | None) -> Iterator[str]:
        """The body of the reply to a page. connection: the one it goes to, if known, to
        notice at once that it was closed."""
        quiet = 0.0
        try:
            yield "retry: 1000\n\n"
            while not client.dropped:
                try:
                    message = client.queue.get(timeout=min(_POLL, self._heartbeat))
                except queue.Empty:
                    quiet += min(_POLL, self._heartbeat)
                    if connection is not None and _is_closed(connection):
                        return
                    if quiet < self._heartbeat:
                        continue
                    message = _message("ping", {})
                quiet = 0.0
                yield message
        finally:
            self.disconnect(client)


def _is_closed(connection: socket.socket) -> bool:
    try:
        return (bool(select.select([connection], [], [], 0)[0])
                and connection.recv(1, socket.MSG_PEEK) == b"")
    except (OSError, ValueError):
        return True
