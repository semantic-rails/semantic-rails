"""A caller-supplied wall-clock deadline for managed warehouse connections."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TypeVar

from ._warehouse_errors import ConnectionFailed, warehouse_error

T = TypeVar("T")


class DeadlineExpired(Exception):
    """The caller's wall-clock deadline has passed."""


@dataclass
class ConnectionWorker:
    deadline: ConnectionDeadline
    pending: queue.SimpleQueue[Callable[[], None] | None] = field(default_factory=queue.SimpleQueue)

    def call(self, execute: Callable[[], T], *, streaming: bool) -> T:
        self.deadline.check()
        result: Future[T] = Future()

        def run() -> None:
            try:
                self.deadline.check()  # time in the queue counts too
                result.set_result(execute())
            except BaseException as exc:
                result.set_exception(exc)

        self.pending.put(run)
        # A streaming sink belongs to the caller until its driver relinquishes it.
        if not streaming and not wait([result], self.deadline.remaining)[0]:
            raise DeadlineExpired
        value = result.result()
        self.deadline.check()
        return value


@dataclass(frozen=True)
class ConnectionDeadline:
    end: float
    slot: threading.Lock

    @property
    def remaining(self) -> float:
        return min(threading.TIMEOUT_MAX, max(0.0, self.end - time.monotonic()))

    def check(self) -> None:
        if not self.remaining:
            raise DeadlineExpired

    @contextmanager
    def opened(
        self, create: Callable[[], T], close: Callable[[T], None]
    ) -> Iterator[tuple[T, ConnectionWorker]]:
        """The worker owns its driver from open through its last statement and cleanup."""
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
        session = ConnectionWorker(self)
        finished = threading.Event()

        def worker() -> None:
            try:
                try:
                    connection = create()
                except BaseException as exc:
                    ready.set_exception(exc)
                    return
                ready.set_result(connection)
                try:
                    while (run := session.pending.get()) is not None:
                        run()
                finally:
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
            yield ready.result(), session
        finally:
            session.pending.put(None)
            if not finished.wait(self.remaining):
                raise error


active_deadline: ContextVar[ConnectionDeadline | None] = ContextVar(
    "connection_deadline", default=None
)


@contextmanager
def connection_deadline(seconds: float | None, slot: threading.Lock) -> Iterator[None]:
    current = ConnectionDeadline(time.monotonic() + seconds, slot) if seconds else None
    with deadline_scope(current):
        yield


@contextmanager
def deadline_scope(current: ConnectionDeadline | None) -> Iterator[None]:
    token = active_deadline.set(current)
    try:
        yield
    finally:
        active_deadline.reset(token)
