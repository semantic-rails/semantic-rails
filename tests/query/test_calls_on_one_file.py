"""Query MCP calls that overlap on one DuckDB file, and the connections that take turns instead.

Rules held:
- A file stays locked against another process for as long as any call reads it: rewritten under a
  reader, a DuckDB file gives wrong rows, not an error. The last call to end frees it.
- Calls on one file share its database, not their sessions: each keeps its own time zone and
  timeout, and the memory it would have alone. A file put in its place is read by the next call.
- An embedder's factory and executor, DuckLake and MotherDuck are used by one call at a time.
"""

import shutil
import subprocess
import sys
import threading
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from semantic_rails._connection import opened
from semantic_rails._connection_adapters import SharedFiles
from semantic_rails.query_mcp._tools import Operator

ORDERS = "SELECT count(*) AS n FROM shop.orders"
WRITER = """
import duckdb, sys
try:
    db = duckdb.connect(sys.argv[1])
except duckdb.IOException:
    sys.exit("locked")
db.execute("DELETE FROM shop.orders WHERE order_id = (SELECT min(order_id) FROM shop.orders)")
db.close()
"""


@pytest.fixture
def copy(shop, tmp_path):
    """A file of the test's own, since it is written."""
    return shutil.copy(shop.connection["path"], tmp_path / "copy.duckdb")


def _write(path) -> str:
    done = subprocess.run(
        [sys.executable, "-c", WRITER, str(path)], capture_output=True, text=True, timeout=60
    )
    return done.stderr.strip() if done.returncode else "written"


def _call(stack, operator, shop, path):
    stack.enter_context(operator.connected(shop.package))
    return stack.enter_context(opened(shop.package, {"path": str(path)}))


def test_a_file_is_not_written_while_a_call_reads_it(shop, copy):
    operator = Operator(True, None, None)
    with ExitStack() as long:
        reading = _call(long, operator, shop, copy)
        ((before,),) = [tuple(row.values()) for row in reading.adapter.query(ORDERS)]
        with ExitStack() as short:
            other = _call(short, operator, shop, copy)
            assert other.adapter.query(ORDERS) == [{"n": before}]
            assert _write(copy) == "locked"
        assert _write(copy) == "locked"  # one call has ended, the other still reads
        assert reading.adapter.query(ORDERS) == [{"n": before}]
    assert _write(copy) == "written"
    with ExitStack() as after:
        assert _call(after, operator, shop, copy).adapter.query(ORDERS) == [{"n": before - 1}]


def test_calls_on_one_file_keep_their_own_session_and_memory(copy):
    files = SharedFiles()
    limit = "SELECT current_setting('memory_limit') AS bytes"
    zone = "SELECT current_setting('TimeZone') AS zone"
    slow = "SELECT count(*) AS n FROM range(100000) a(i), range(100000) b(j) WHERE i * j % 7 = 3"
    one = files.join(str(copy), None, "100000000B")
    alone = one.query(limit)
    two = files.join(str(copy), None, "100000000B")
    assert two.query(limit) != alone  # raised: two calls, twice the memory
    two.close()
    two = files.join(str(copy), None, "100000000B")
    assert one.query(zone, limits={"time_zone": "Asia/Tokyo"}) == [{"zone": "Asia/Tokyo"}]
    assert two.query(zone, limits={"time_zone": "Europe/Paris"}) == [{"zone": "Europe/Paris"}]
    stopped = []

    def runs_too_long():
        with pytest.raises(Exception, match="failed"):
            one.query(slow, limits={"statement_timeout_ms": 300})
        stopped.append(True)

    timed = threading.Thread(target=runs_too_long)
    timed.start()
    while timed.is_alive():
        assert two.query(ORDERS)
    timed.join()
    assert stopped and one.query(ORDERS) == two.query(ORDERS)
    one.close()
    assert two.query(ORDERS)
    two.close()
    assert files._open == [] and _write(copy) == "written"


def test_a_file_put_in_place_of_another_is_read_by_the_next_call(copy, tmp_path):
    files = SharedFiles()
    old = files.join(str(copy), None, None)
    before = old.query(ORDERS)
    newer = tmp_path / "newer.duckdb"
    newer.write_bytes(copy.read_bytes())
    assert _write(newer) == "written"
    newer.replace(copy)
    new = files.join(str(copy), None, None)
    assert new.query(ORDERS) == [{"n": before[0]["n"] - 1}] and old.query(ORDERS) == before
    old.close()
    new.close()
    assert files._open == []


@pytest.mark.parametrize(
    ("warehouse", "supplied", "together"),
    [
        ("duckdb", None, True),
        ("snowflake", None, True),
        ("ducklake", None, False),
        ("motherduck", None, False),
        ("duckdb", {"path": "x"}, True),
        ("ducklake", {"catalog_path": "x"}, False),
        ("duckdb", SimpleNamespace(execute=None), False),
    ],
)
def test_which_calls_take_turns(warehouse, supplied, together):
    factory = None if supplied is None else lambda: supplied
    operator = Operator(True, None, None, factory)
    package = SimpleNamespace(warehouse=warehouse)
    second = threading.Event()

    def other():
        with operator.connected(package) as connection:
            assert connection is supplied
            second.set()

    with operator.connected(package):
        thread = threading.Thread(target=other)
        thread.start()
        assert second.wait(30 if together else 0.2) is together
        with operator.connected(package, dry_run=True) as connection:  # opens nothing: no turn
            assert connection is None
    thread.join(30)
    assert second.is_set()
