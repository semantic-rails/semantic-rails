"""The public API: calls made at once from several threads, the first calls included (the smoke tests:
each test starts an interpreter of its own, so the calls it makes are the first that process makes).

Rules held:
- No call made at once with others raises: each gives a result.
- Every such result equals the result of the same call made alone afterwards, key for key (a field named
  `seconds`, which is a time taken and not part of an answer, is left out of the comparison).
- "every later call in that process": the call made alone after the threads gives a result too.

Calls made at once on a `Package` that other calls have already used are held in the unit tests
(tests/unit/api/test_query_dry_run.py)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

pytestmark = pytest.mark.smoke

THREADS = 8

PROGRAM = r'''
import json, sys, threading

pigeon, function, threads = sys.argv[1], sys.argv[2], int(sys.argv[3])

import semantic_rails as sr

CALL = {"metrics": ["emails_sent"], "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"}}


def dump(value):
    return value if isinstance(value, str) else value.model_dump(mode="json")


def prepare():
    """What the call needs that is not the call itself, made before the threads start."""
    if function in ("load_package", "check_package"):
        return None                     # these two take the folder: nothing at all has been called before
    package = sr.load_package(pigeon)
    if function == "render_text":
        return sr.query(package, CALL, dry_run=True)
    return package


CALLS = {
    "load_package": lambda made: sr.load_package(pigeon),
    "check_package": lambda made: sr.check_package(pigeon, live=False),
    "catalog": lambda made: sr.catalog(made),
    "query": lambda made: sr.query(made, CALL, dry_run=True),
    "export_contract": lambda made: sr.export_contract(made, physical_types=False),
    "render_text": lambda made: sr.render_text(made),
    "values": lambda made: sr.values(made, "account.plan"),
    "profile": lambda made: sr.profile(made, "credit_balances_daily"),
}


def outcome(made):
    try:
        return {"result": dump(CALLS[function](made))}
    except BaseException as error:
        return {"raised": type(error).__name__, "text": str(error)[:300]}


made = prepare()

barrier = threading.Barrier(threads)
at_once = [None] * threads


def run(i):
    try:
        barrier.wait(timeout=30)
    except threading.BrokenBarrierError:
        pass
    at_once[i] = outcome(made)


workers = [threading.Thread(target=run, args=(i,)) for i in range(threads)]
for worker in workers:
    worker.start()
for worker in workers:
    worker.join(timeout=120)
print(json.dumps({"at_once": at_once, "alone": outcome(made)}))
'''


def _less_seconds(value):
    """The value without any key named `seconds`: a time taken differs from call to call."""
    if isinstance(value, dict):
        return {k: _less_seconds(v) for k, v in value.items() if k != "seconds"}
    if isinstance(value, list):
        return [_less_seconds(v) for v in value]
    return value


def _run(function: str, pigeon_dir: pathlib.Path, tmp_path: pathlib.Path) -> dict:
    program = tmp_path / "calls_at_once.py"
    program.write_text(PROGRAM, encoding="utf-8")
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
        PYTHONDONTWRITEBYTECODE="1",
    )
    done = subprocess.run(
        [sys.executable, str(program), str(pigeon_dir), function, str(THREADS)],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=tmp_path,
        env=env,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    said = json.loads(done.stdout.strip().splitlines()[-1])
    return said


FUNCTIONS = [
    "check_package",
    "load_package",
    "catalog",
    "query",
    "export_contract",
    "render_text",
    "values",
    "profile",
]


@pytest.mark.parametrize("function", FUNCTIONS)
def test_first_calls_made_at_once_each_give_what_the_call_gives_alone(
    function, pigeon_dir, tmp_path
):
    said = _run(function, pigeon_dir, tmp_path)
    raised = [o for o in said["at_once"] if o is None or "result" not in o]
    assert raised == [], raised[:2]
    assert "result" in said["alone"], said["alone"]  # "every later call in that process"
    alone = _less_seconds(said["alone"]["result"])
    assert len(said["at_once"]) == THREADS
    for outcome in said["at_once"]:
        assert _less_seconds(outcome["result"]) == alone
