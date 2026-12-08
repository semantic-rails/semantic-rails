from __future__ import annotations

import fnmatch
import pathlib
from dataclasses import dataclass, field

from . import bank, facts, report
from .calls import Caller
from .score import Scorer
from .warehouses import Warehouse, WarehouseProblem


class Failed(Exception):
    """A test failed. The text is the whole report."""


class NotRun(Exception):
    """A test is not run here. The text says why, in one line."""


@dataclass
class Options:
    warehouse: str = "duckdb"
    groups: list[str] = field(default_factory=list)
    cases: list[str] = field(default_factory=list)  # ids, or patterns with * and ?
    engine_module: str = "semantic_rails"
    warehouse_config: str | None = None
    cases_dir: pathlib.Path = bank.CASES


class Suite:
    def __init__(self, options: Options) -> None:
        self.options = options
        self.cases = bank.load_cases(options.cases_dir)
        self.datasets = bank.load_datasets()
        self.problem: str | None = None  # the run cannot start; every test fails with this
        try:
            self.warehouse = Warehouse(options.warehouse, self.datasets, options.warehouse_config)
        except WarehouseProblem as error:
            self.problem = str(error)
            self.warehouse = Warehouse("duckdb", self.datasets)
        self.caller = Caller(options.engine_module, self.warehouse, self.cases)
        self.scorer = Scorer(self)
        self.results: dict[
            str, dict[str, str]
        ] = {}  # case id -> test name -> passed | failed | skipped
        self.blocked: set[str] = set()  # cases the runner itself could not ask; never excused
        self.skips: dict[str, str] = {}  # case id -> why its own test was not run
        self._zones: dict[str, str] = {}

    # ------------------------------------------------------------ which cases, facts and twins
    def selected(self) -> list[str]:
        options = self.options
        out = []
        for case_id, case in self.cases.items():
            if options.groups and case["group"] not in options.groups:
                continue
            if options.cases and not any(
                fnmatch.fnmatchcase(case_id, pattern) for pattern in options.cases
            ):
                continue
            out.append(case_id)
        return out

    def runs_here(self, case_id: str) -> tuple[bool, str]:
        return bank.runs_here(
            self.cases[case_id], self.warehouse.name, self.datasets, self.warehouse.loaded()
        )

    def fact_ids(self) -> list[str]:
        out = []
        for case_id in self.selected():
            if self.runs_here(case_id)[0]:
                out += [
                    f"{case_id}::{name}"
                    for name in facts.facts_of(self.cases[case_id], self.warehouse.name)
                ]
        return out

    def twin_ids(self) -> list[str]:
        out = []
        for case_id in self.selected():
            if self.runs_here(case_id)[0]:
                out += [
                    f"{case_id}::{name}"
                    for name in facts.twins_of(
                        self.cases[case_id], self.warehouse.name, self.warehouse.loaded()
                    )
                ]
        return out

    def tests_of(self, case_id: str) -> set[str]:
        """The name of every test a case has in this run: its own, its facts and its twins."""
        names = {"case"}
        if self.runs_here(case_id)[0]:
            case = self.cases[case_id]
            names.update(facts.facts_of(case, self.warehouse.name))
            names.update(facts.twins_of(case, self.warehouse.name, self.warehouse.loaded()))
        return names

    def datasets_used(self) -> list[str]:
        """Every dataset a selected case reads here, its twins' included."""
        used: set[str] = set()
        for case_id in self.selected():
            if not self.runs_here(case_id)[0]:
                continue
            case = self.cases[case_id]
            if case.get("dataset"):
                used.add(case["dataset"])
            if "renamed" in facts.twins_of(case, self.warehouse.name, self.warehouse.loaded()):
                used.add(bank.RENAMED[case["dataset"]][1])
            same = (case.get("expect") or {}).get("same_as_case")
            if same and same.get("id") in self.cases and self.cases[same["id"]].get("dataset"):
                used.add(self.cases[same["id"]]["dataset"])
        return sorted(used)

    def package_timezone(self, package: str) -> str:
        """timezone: in a package's package.yml; UTC when it has none."""
        if package not in self._zones:
            zone = "UTC"
            try:
                doc = bank.read_yaml(bank.PACKAGES / package / "package.yml")
                if isinstance(doc, dict) and isinstance(doc.get("timezone"), str):
                    zone = doc["timezone"]
            except Exception:  # noqa: BLE001
                pass
            self._zones[package] = zone
        return self._zones[package]

    # ------------------------------------------------------------ the tests
    def check_case(self, case_id: str) -> None:
        """The case's own test: ask the engine, score. Raises Failed or NotRun."""
        case = self.cases[case_id]
        here, why = self.runs_here(case_id)
        if not here:
            self.skips[case_id] = why
            raise NotRun(why)
        if self.problem:
            raise Failed(self.problem)
        out = self.caller.outcome(case_id)
        if out.blocked:
            self.blocked.add(
                case_id
            )  # the runner's own trouble: the list excuses an engine, not this
        problems = self.scorer.score(case, out)
        if problems:
            expect = bank.expect_on(case, self.warehouse.name)
            raise Failed(report.case_report(case, expect, out, problems, self.warehouse.name))

    def check_fact(self, fact_id: str) -> None:
        case_id, name = fact_id.rsplit("::", 1)
        case = self.cases[case_id]
        if self.problem:
            raise Failed(self.problem)
        not_checked = (case.get("facts_not_checked") or {}).get(name)
        if not_checked:  # The case's own word
            raise NotRun("not checked on this case: " + " ".join(str(not_checked).split()))
        out = self.caller.outcome(case_id)
        try:
            problems = facts.FACTS[name](self, case, out)
        except facts.NotChecked as skipped:
            raise NotRun(f"not checked: {skipped} (see test_case[{case_id}])") from None
        if problems:
            raise Failed(
                report.fact_report(case, name, facts.WHAT[name], problems, out, self.warehouse.name)
            )

    def check_twin(self, twin_id: str) -> None:
        case_id, name = twin_id.rsplit("::", 1)
        case = self.cases[case_id]
        if self.problem:
            raise Failed(self.problem)
        try:
            problems = facts.TWINS[name](self, case)
        except facts.NotChecked as skipped:
            raise NotRun(f"not checked: {skipped} (see test_case[{case_id}])") from None
        if problems:
            out = self.caller.outcome(case_id, name)
            raise Failed(
                report.fact_report(
                    case, name, facts.WHAT[name], problems, out, self.warehouse.name, twin=True
                )
            )

    def record(self, case_id: str, test: str, outcome: str) -> None:
        self.results.setdefault(case_id, {})[test] = outcome

    def status(self, case_id: str) -> tuple[str, str]:
        """A case's line in the tally: (status, note)."""
        seen = self.results.get(case_id, {})
        if case_id in self.skips or seen.get("case") == "skipped":
            return "not here", self.skips.get(case_id, "")
        failed = sorted(test for test, outcome in seen.items() if outcome == "failed")
        if case_id in self.blocked:
            return "FAIL", "the runner could not make the call"
        if failed:
            return "FAIL", "" if failed == ["case"] else "failed in " + ", ".join(failed)
        whole = self.tests_of(case_id) <= set(seen)
        return ("ok", "") if whole else ("part run", "not every test of it ran")

    def close(self) -> None:
        self.warehouse.close()
