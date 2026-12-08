"""One test per case, named by the case id.

  test_case[<id>]             the case itself: the call its kind names, scored against its answer
  test_fact[<id>::<fact>]     one fact every such case is also checked for
  test_twin[<id>::<twin>]     the case asked again as a dry run, or on a renamed copy of its tables

conftest.py collects the tests; the scoring is in caselib/. Nothing here imports the engine:
caselib/engine.py is the one door.
"""

from __future__ import annotations

import pytest
from caselib.session import Failed, NotRun, Suite


def _run(check, name: str) -> None:
    report = skipped = None
    try:
        check(name)
    except NotRun as error:
        skipped = str(error)
    except Failed as error:
        report = str(error)
    if skipped is not None:
        pytest.skip(skipped)
    if report is not None:
        pytest.fail(report, pytrace=False)


def test_case(suite: Suite, case_id: str) -> None:
    _run(suite.check_case, case_id)


def test_fact(suite: Suite, fact_id: str) -> None:
    _run(suite.check_fact, fact_id)


def test_twin(suite: Suite, twin_id: str) -> None:
    _run(suite.check_twin, twin_id)
