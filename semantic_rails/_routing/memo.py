from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from typing import Any

from semantic_rails.package_model import LoadedPackage

# ---------------------------------------------------------------- the routes of a table, once
# The ways of a loaded package depend on the package alone, which never changes once loaded, so
# each is worked out once per package and kept: a catalog that asks the router one question per
# table and name, or a contract that walks every way, reads each table's routes once.
# The memo is keyed by the package through a weak reference with no callback and
# holds no strong reference to it. The memo is read and written under one lock, which is never
# held for a computation; a key one thread is working out is waited for by the
# others rather than worked out again. No reply depends on whether it is warm.
_MEMO_LOCK = threading.Lock()
_MEMOS: dict[int, tuple[weakref.ref[LoadedPackage], dict[tuple[Any, ...], Any]]] = {}


def _memo(package: LoadedPackage) -> dict[tuple[Any, ...], Any]:
    """The package's memo; the caller holds `_MEMO_LOCK`."""
    held = _MEMOS.get(id(package))
    if held is not None and held[0]() is package:
        return held[1]
    for key in [key for key, (ref, _) in _MEMOS.items() if ref() is None]:
        del _MEMOS[key]
    memo: dict[tuple[Any, ...], Any] = {}
    _MEMOS[id(package)] = (weakref.ref(package), memo)
    return memo


def _once(package: LoadedPackage, key: tuple[Any, ...], work: Callable[[], Any]) -> Any:
    """What `work` gives for this package and key, worked out the first time it is asked. A
    work that raises leaves nothing behind: the next asker works it out again."""
    with _MEMO_LOCK:
        memo = _memo(package)
        held = memo.get(key, _MISSING)
        while held is _WORKING:  # another thread is working it out
            _MEMO_DONE.wait()
            held = memo.get(key, _MISSING)
        if held is not _MISSING:
            return held
        memo[key] = _WORKING
    try:
        value = work()
    except BaseException:
        with _MEMO_LOCK:
            del memo[key]
            _MEMO_DONE.notify_all()
        raise
    with _MEMO_LOCK:
        memo[key] = value
        _MEMO_DONE.notify_all()
    return value


_MEMO_DONE = threading.Condition(_MEMO_LOCK)
_MISSING = object()
_WORKING = object()
