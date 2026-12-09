"""A caller-supplied wall-clock deadline for managed warehouse connections."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TypeVar

from ._warehouse_errors import ConnectionFailed, warehouse_error

T = TypeVar("T")


@dataclass(frozen=True)
class ConnectionDeadline:
    end: float
    slot: threading.Lock

    @property
    def remaining(self) -> float:
        return min(threading.TIMEOUT_MAX, max(0.0, self.end - time.monotonic()))

    @contextmanager
    def opened(self, create: Callable[[], T], close: Callable[[T], None]) -> Iterator[T]:
        """The worker owns open and close, including after the caller stops waiting."""
        error = ConnectionFailed(
            warehouse_error("timeout", "The warehouse connection deadline expired.")
        )
        if not self.remaining:
            raise error
        if not self.slot.acquire(blocking=False):
            raise ConnectionFailed(
                warehouse_error("timeout", "The previous warehouse call is still finishing.")
            )
        ready: Future[T] = Future()
        release = threading.Event()
        finished = threading.Event()

        def worker() -> None:
            try:
                try:
                    connection = create()
                except BaseException as exc:
                    ready.set_exception(exc)
                    return
                ready.set_result(connection)
                release.wait()
                close(connection)
            finally:
                self.slot.release()
                finished.set()

        try:
            threading.Thread(target=worker, name="semantic-rails-connect", daemon=True).start()
        except RuntimeError:
            self.slot.release()
            raise
        try:
            done, _ = wait([ready], self.remaining)
            if not done:
                raise error
            yield ready.result()
        finally:
            release.set()
            if not finished.wait(self.remaining):
                raise error


active_deadline: ContextVar[ConnectionDeadline | None] = ContextVar(
    "connection_deadline", default=None
)


@contextmanager
def connection_deadline(seconds: float | None, slot: threading.Lock) -> Iterator[None]:
    current = ConnectionDeadline(time.monotonic() + seconds, slot) if seconds else None
    token = active_deadline.set(current)
    try:
        yield
    finally:
        active_deadline.reset(token)
