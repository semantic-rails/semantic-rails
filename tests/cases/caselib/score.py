"""Scoring one case: what the engine sent back against what the case expects.

  defined, composed that verdict; every row equal, in sequence when ordered; the reply's column
  names equal the case's; every listed result field equal. Rows equal to a must_not_return or
  near_misses entry fail, with the entry's label. more_than_one_meaning that verdict, rows null, and
  each reading the case lists is offered not_available that verdict and reason, rows null (or, only
  where the case has acceptable_if_answered, exactly those rows with the marks it lists)
  invalid_request that verdict, rows null; the errors[] entry is a listed result field failed that
  verdict, rows null, sql filled, warehouse_error.kind and message (or, only where the case has
  acceptable_if_answered, exactly those rows: a value whose type the warehouse may or may not take)
  load PackageInvalid or a load; each finding by code, severity, file, line and fix check, catalog,
  values, contract, profile findings, names, rows and result fields

The engine's SQL text is never compared with anything.

Each difference is one Problem. A case passes when there is none."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from typing import Any

from . import bank
from .calls import Outcome
from .paths import MISSING, brief, check_field, resolve, without
from .values import deep_equal, first_difference, rows_equal, show_row


@dataclass
class Problem:
    what: str  # verdict, reason, rows, columns, field, text, findings, near miss, ...
    expected: str
    got: str
    note: str = ""
    path: str = ""  # for a result field: its path


REFUSALS = ("more_than_one_meaning", "not_available", "invalid_request")


def got_verdict(out: Outcome) -> str:
    if out.blocked or out.raised is not None or not isinstance(out.reply, dict):
        return "no reply"
    verdict = out.reply.get("verdict")
    reason = out.reply.get("reason")
    return f"{verdict}, {reason}" if reason else str(verdict)


def describe_rows(rows: Any) -> str:
    if rows is None:
        return "no rows"
    if not isinstance(rows, list):
        return type(rows).__name__
    return f"{len(rows)} row" + ("" if len(rows) == 1 else "s")


class Scorer:
    def __init__(self, suite: Any) -> None:
        self.suite = suite  # session.Suite: cases, warehouse, caller

    # ------------------------------------------------------------ entry
    def score(self, case: dict, out: Outcome) -> list[Problem]:
        expect = bank.expect_on(case, self.suite.warehouse.name)
        kind = case["kind"]
        problems: list[Problem] = []
        if out.blocked:
            return [Problem("call", "the call made", out.blocked)]
        want_raise = expect.get("raises")
        if want_raise == "TypeError":
            # A Package rebuilt from its own dump (setup.package): every public
            # function given one raises TypeError saying to call load_package.
            if out.raised is None:
                problems.append(
                    Problem(
                        "raises",
                        "TypeError: the Package was rebuilt from its dump, not loaded",
                        f"{out.function}() returned {brief(out.reply, 160)}",
                    )
                )
            elif not isinstance(out.raised, TypeError):
                problems.append(
                    Problem("raises", "TypeError saying to call load_package", out.raised_line())
                )
            elif (case.get("setup") or {}).get(
                "package"
            ) == "rebuilt_from_dump" and "load_package" not in str(out.raised):
                problems.append(
                    Problem(
                        "raises",
                        "TypeError whose text says to call load_package",
                        " ".join(str(out.raised).split())[:300],
                    )
                )
            return problems
        if kind == "query":
            problems += self._query(case, expect, out)
        elif kind == "load":
            problems += self._load(case, expect, out)
        else:
            problems += self._other(case, expect, out, want_raise)
        if out.raised is None or (kind == "load" and out.findings is not None):
            problems += self._fields(expect, out)
        elif want_raise and out.findings is not None and type(out.raised).__name__ == want_raise:
            # The exception the case expects: its findings are read by path, as {"findings": [...]}.
            problems += self._fields(expect, out, {"findings": out.findings})
        problems += self._text(expect, out)
        problems += self._nowhere(expect, out)
        problems += self._executor(case, expect, out)
        problems += self._same_as(case, expect, out)
        problems += self._threads(case, out)
        problems += [
            Problem("warehouse log", "what the case asks of the warehouse's own log", line)
            for line in out.log_problems
        ]
        problems += [
            Problem("package", "Package.root is the resolved absolute path of the folder", line)
            for line in out.setup_problems
        ]
        return problems

    # ------------------------------------------------------------ kind query
    def _query(self, case: dict, expect: dict, out: Outcome) -> list[Problem]:
        want = expect.get("verdict")
        want_text = want + (", " + expect["reason"] if expect.get("reason") else "")
        if out.raised is not None:
            note = "query never raises for anything about the call"
            return [Problem("verdict", want_text, out.raised_line(), note)]
        reply = out.reply
        if not isinstance(reply, dict) or "verdict" not in reply:
            return [Problem("verdict", want_text, f"a reply with no verdict: {brief(reply, 200)}")]
        problems: list[Problem] = []
        verdict, reason, rows = reply.get("verdict"), reply.get("reason"), reply.get("rows")
        dry = bank.is_dry(case) or out.variant == "dry_run"
        acceptable = expect.get("acceptable_if_answered") or []

        answered_instead = (
            want in ("not_available", "failed") and acceptable and verdict in bank.ANSWERED
        )
        if verdict != want and not answered_instead:
            problems.append(
                Problem("verdict", want_text, got_verdict(out) + "; " + describe_rows(rows))
            )
        elif want == "not_available" and not answered_instead and reason != expect.get("reason"):
            problems.append(Problem("reason", str(expect.get("reason")), str(reason)))

        if want in bank.ANSWERED:
            if verdict in bank.ANSWERED:
                problems += self._answer_rows(case, expect, reply, dry)
            if rows is not None:
                problems += self._forbidden_rows(expect, rows)
        else:
            if answered_instead:
                problems += self._acceptable(acceptable, reply)
            elif rows is not None:
                problems.append(
                    Problem("rows", "no rows (null): nothing runs", describe_rows(rows))
                )
            if rows is not None:
                problems += self._forbidden_rows(expect, rows)
            if want == "more_than_one_meaning" and verdict == want:
                problems += self._readings(expect, reply)
            if want == "failed" and verdict == want:
                problems += self._failed(case, expect, reply)
        return problems

    def _answer_rows(self, case: dict, expect: dict, reply: dict, dry: bool) -> list[Problem]:
        problems: list[Problem] = []
        rows = reply.get("rows")
        names = [
            column.get("name") for column in reply.get("columns") or [] if isinstance(column, dict)
        ]
        if expect.get("columns") is not None and names != list(expect["columns"]):
            problems.append(
                Problem(
                    "columns",
                    str(list(expect["columns"])),
                    str(names),
                    "the reply's columns, by name and in order: the time column, then by, then metrics",
                )
            )
        if dry:
            if rows is not None:
                problems.append(Problem("rows", "no rows (null) on a dry run", describe_rows(rows)))
            return problems
        if expect.get("rows") is None:
            if rows is None:
                problems.append(Problem("rows", "rows", "no rows (null)"))
            return problems
        ordered = bool(expect.get("ordered"))
        difference = first_difference(expect["rows"], rows, ordered)
        if difference is not None:
            order = self._order_words(case, expect) if ordered else "in any order"
            problems.append(
                Problem(
                    "rows",
                    describe_rows(expect["rows"]) + (", " + order if order else ""),
                    describe_rows(rows),
                    "first difference   " + difference,
                )
            )
            if ordered and rows is not None and rows_equal(expect["rows"], rows, ordered=False):
                problems.append(
                    Problem(
                        "order", order or "the rows in sequence", "the same rows in another order"
                    )
                )
        return problems

    @staticmethod
    def _order_words(case: dict, expect: dict) -> str:
        call = bank.call_map(case)
        if call.get("order"):
            return "in the call's order (" + ", ".join(map(str, call["order"])) + ")"
        lead = (
            [(call.get("time") or {}).get("grain")] if (call.get("time") or {}).get("grain") else []
        ) + list(call.get("by") or [])
        if not lead:
            return ""
        shown = (expect.get("columns") or lead)[: len(lead)]
        return "in the default order (" + ", ".join(map(str, shown)) + ")"

    @staticmethod
    def _forbidden_rows(expect: dict, rows: Any) -> list[Problem]:
        problems: list[Problem] = []
        for name, label in (("must_not_return", "must not return"), ("near_misses", "near miss")):
            for block in expect.get(name) or []:
                if block.get("rows") is None:
                    continue
                if rows_equal(block["rows"], rows, bool(block.get("ordered"))):
                    problems.append(
                        Problem(
                            label,
                            "any rows but these",
                            f'"{block.get("meaning")}"',
                            "the result equals this wrong answer, row for row",
                        )
                    )
        return problems

    @staticmethod
    def _acceptable(blocks: list[dict], reply: dict) -> list[Problem]:
        rows = reply.get("rows")
        marks_have: set[str] = set()
        for column in reply.get("columns") or []:
            if isinstance(column, dict):
                marks_have.update(column.get("marks") or [])
        for block in blocks:
            if block.get("rows") is not None and rows_equal(
                block["rows"], rows, bool(block.get("ordered"))
            ):
                lacking = [mark for mark in block.get("marks") or [] if mark not in marks_have]
                if lacking:
                    return [
                        Problem(
                            "marks",
                            f"the marks {block.get('marks')} on the answer",
                            f"marks {sorted(marks_have)}",
                            f'the rows are the accepted answer "{block.get("meaning")}", but unmarked',
                        )
                    ]
                return []
        return [
            Problem(
                "rows",
                "a refusal, or exactly the rows of acceptable_if_answered",
                describe_rows(rows),
                "an answer is accepted here only when it is the one the case lists",
            )
        ]

    @staticmethod
    def _readings(expect: dict, reply: dict) -> list[Problem]:
        """Each reading the case lists must be offered: in options, or in routing[].ways or by_name."""
        problems: list[Problem] = []
        offered = [
            option.get("send") for option in reply.get("options") or [] if isinstance(option, dict)
        ]
        named: list[str] = []
        for entry in reply.get("routing") or []:
            for key in ("ways", "by_name"):
                for way in (entry or {}).get(key) or []:
                    # A routing way's send is text, the reference to send: for a composed count the
                    # reference inside the brackets, in full (user.account). A call fragment there
                    # is no way's send and offers nothing.
                    sent = way.get("send") if isinstance(way, dict) else None
                    if isinstance(sent, str) and sent:
                        named.append(sent)

        def leaves(value: Any) -> list[str]:
            if isinstance(value, str):
                return [value]
            if isinstance(value, dict):
                return [leaf for inner in value.values() for leaf in leaves(inner)]
            if isinstance(value, list):
                return [leaf for inner in value for leaf in leaves(inner)]
            return []

        def within(small: Any, big: Any) -> bool:
            if isinstance(small, dict):
                return isinstance(big, dict) and all(
                    key in big and within(value, big[key]) for key, value in small.items()
                )
            return deep_equal(small, big)

        for block in expect.get("options") or []:
            send = block.get("send")
            if send is None:
                continue
            # An option's send for a composed count is exactly {"metrics": [<that one entry>]}, the
            # call's other metrics not repeated. Only an option's send has that shape: a routing
            # way's send is text, so a composed reading is offered in options only.
            in_options = any(within(send, option) for option in offered if option is not None)
            words = leaves(send)
            in_routing = bool(words) and all(word in named for word in words)
            if not (in_options or in_routing):
                problems.append(
                    Problem(
                        "options",
                        f"the reading offered: send {brief(send)}",
                        f"options send {brief(offered)}; routing names {brief(named)}",
                        f'the reading is "{block.get("meaning")}"',
                    )
                )
        return problems

    @staticmethod
    def _failed(case: dict, expect: dict, reply: dict) -> list[Problem]:
        problems: list[Problem] = []
        error = reply.get("warehouse_error") or {}
        reasons = reply.get("null_reasons") or {}
        withheld = (case.get("caller_view") or {}).get("sees_sql") is False
        if expect.get("failed_kind") and error.get("kind") != expect["failed_kind"]:
            problems.append(
                Problem(
                    "field",
                    f"warehouse_error.kind {expect['failed_kind']}",
                    f"warehouse_error.kind {error.get('kind')}",
                )
            )
        if not withheld:
            if not reply.get("sql"):
                problems.append(
                    Problem(
                        "field",
                        "sql filled: the compiled statement",
                        "sql null",
                        "a failed reply shows its SQL",
                    )
                )
            # A case that fixes warehouse_error.message itself is scored on it by its result fields:
            # under a row condition the message is withheld whatever sees_sql says, so the message
            # is asked for here only where the case does not say what it is.
            fixed = "warehouse_error.message" in (expect.get("result_fields") or {})
            fixed = fixed or "warehouse_error.message" in (expect.get("failed_fields") or {})
            if not fixed and not error.get("message"):
                problems.append(
                    Problem("field", "warehouse_error.message: the warehouse's own text", "nothing")
                )
        for path in ("rows_total", "column_summaries"):
            if reply.get(path) is not None:
                problems.append(
                    Problem(
                        "field",
                        f"{path} null: nothing partial is returned",
                        brief(reply.get(path), 120),
                    )
                )
        if reasons.get("rows") not in (None, "failed"):
            problems.append(Problem("field", "null_reasons.rows failed", str(reasons.get("rows"))))
        for path, want in (expect.get("failed_fields") or {}).items():
            diff = check_field(reply, path, want)
            if diff is not None:
                problems.append(
                    Problem(
                        "field",
                        diff.expected + " (asked because the reply is failed)",
                        diff.got,
                        path=diff.path,
                    )
                )
        return problems

    # ------------------------------------------------------------ kind load
    def _load(self, case: dict, expect: dict, out: Outcome) -> list[Problem]:
        engine = self.suite.caller.engine()
        raised = out.raised
        if expect.get("raises") == "PackageInvalid":
            if raised is None:
                listed = ", ".join(f.get("code", "?") for f in out.findings or []) or "no finding"
                return [
                    Problem(
                        "load", "PackageInvalid: the package must not load", f"it loaded ({listed})"
                    )
                ]
            if not isinstance(raised, engine.PackageInvalid):
                return [
                    Problem("load", "PackageInvalid, carrying every finding", out.raised_line())
                ]
            if out.findings is None:
                return [
                    Problem(
                        "load",
                        "PackageInvalid with report.static.findings",
                        "PackageInvalid with no report",
                    )
                ]
        else:
            if raised is not None:
                got = out.raised_line()
                if isinstance(raised, engine.PackageInvalid):
                    listed = "; ".join(self._finding_line(f) for f in out.findings or [])
                    got = f"PackageInvalid: {listed or 'no finding listed'}"
                return [Problem("load", "the package loads", got)]
        return self._findings(case, expect, out.findings or [], [])

    @staticmethod
    def _finding_line(finding: dict) -> str:
        where = (
            f"{finding.get('file')}:{finding.get('line')}"
            if finding.get("line") is not None
            else str(finding.get("file"))
        )
        return f"{finding.get('code')} ({finding.get('severity')}) at {where}, fix: {finding.get('fix')!r}"

    def _findings(
        self, case: dict, expect: dict, got: list[dict], items: list[dict]
    ) -> list[Problem]:
        """Each expected finding against the reply's: by code, severity, file, line and fix. The fix is
        compared exactly where the case gives the line to write, otherwise by the names it must
        hold. problem is never compared."""
        wanted = expect.get("findings")
        if wanted is None:
            return []
        problems: list[Problem] = []
        left = list(got)

        def fix_ok(want: dict, fix: Any) -> bool:
            if want.get("fix") is not None:
                return isinstance(fix, str) and fix.strip() == str(want["fix"]).strip()
            return isinstance(fix, str) and all(
                str(name) in fix for name in want.get("fix_holds") or []
            )

        def same(want: dict, have: dict, parts: tuple[str, ...]) -> bool:
            for part in parts:
                if part == "fix":
                    if not fix_ok(want, have.get("fix")):
                        return False
                elif want.get(part) != have.get(part):
                    return False
            return True

        every = ("code", "severity", "file", "line", "fix")
        for want in wanted:
            hit = next((i for i, have in enumerate(left) if same(want, have, every)), None)
            if hit is not None:
                left.pop(hit)
                continue
            # check_package's own findings (column_never_read, derived_shadows_column) belong to the
            # columns_exist group. No part says whether they sit in static.findings or in the live
            # item, so the item at the same file and line is accepted too.
            if want.get("code") in ("column_never_read", "derived_shadows_column") and any(
                (
                    item.get("check") == "columns_exist"
                    and (item.get("subject") or {}).get("file") == want.get("file")
                    and (item.get("subject") or {}).get("line") == want.get("line")
                    and fix_ok(want, item.get("fix"))
                )
                for item in items
            ):
                continue
            close = next(
                (have for have in left if same(want, have, ("code", "file"))), None
            ) or next((have for have in left if have.get("code") == want.get("code")), None)
            want_line = self._finding_line(
                {
                    **want,
                    "fix": want.get("fix")
                    if want.get("fix") is not None
                    else "holds " + ", ".join(map(str, want.get("fix_holds") or [])),
                }
            )
            if close is None:
                listed = "; ".join(self._finding_line(f) for f in got) or "no finding"
                problems.append(
                    Problem(
                        "finding", want_line, f"no finding with code {want.get('code')} ({listed})"
                    )
                )
            else:
                differs = [part for part in every if not same(want, close, (part,))]
                problems.append(
                    Problem(
                        "finding",
                        want_line,
                        self._finding_line(close),
                        "differs in " + ", ".join(differs),
                    )
                )
                left.remove(close)  # said once: not again under "also"
        if expect.get("findings_exact", True) and left:
            problems.append(
                Problem(
                    "findings",
                    f"only the {len(wanted)} listed" if wanted else "no finding",
                    "also " + "; ".join(self._finding_line(f) for f in left),
                )
            )
        return problems

    # ------------------------------------------------------------ check, catalog, values, contract, profile
    def _other(
        self, case: dict, expect: dict, out: Outcome, want_raise: str | None
    ) -> list[Problem]:
        engine = self.suite.caller.engine()
        kind = case["kind"]
        if want_raise == "ArgumentInvalid":
            if out.raised is None:
                return [
                    Problem(
                        "raises",
                        "ArgumentInvalid: the connection argument is malformed",
                        f"{out.function}() returned {brief(out.reply, 160)}",
                    )
                ]
            if not isinstance(out.raised, engine.ArgumentInvalid):
                return [Problem("raises", "ArgumentInvalid, carrying findings", out.raised_line())]
            problems = self._findings(case, expect, out.findings or [], [])
            if not out.findings:
                problems.append(
                    Problem(
                        "findings", "ArgumentInvalid.findings with one finding per fault", "none"
                    )
                )
            return problems
        if want_raise == "PackageInvalid":
            # A function that takes a package path loads it as load_package does.
            if out.raised is None:
                return [
                    Problem(
                        "raises",
                        "PackageInvalid: the path does not load",
                        f"{out.function}() returned {brief(out.reply, 160)}",
                    )
                ]
            if not isinstance(out.raised, engine.PackageInvalid):
                return [
                    Problem("raises", "PackageInvalid, carrying every finding", out.raised_line())
                ]
            if out.findings is None:
                return [
                    Problem(
                        "raises",
                        "PackageInvalid with report.static.findings",
                        "PackageInvalid with no report",
                    )
                ]
            return self._findings(case, expect, out.findings or [], [])
        if out.raised is not None:
            return [Problem("call", f"{out.function}() returns", out.raised_line())]
        reply = out.reply
        problems = []
        if kind == "check":
            static = (
                ((reply or {}).get("static") or {}).get("findings") or []
                if isinstance(reply, dict)
                else []
            )
            items = (
                ((reply or {}).get("live") or {}).get("items") or []
                if isinstance(reply, dict)
                else []
            )
            problems += self._findings(case, expect, static, items)
        if kind == "catalog":
            problems += self._names(expect, reply)
        if kind == "values" and expect.get("rows") is not None:
            got_rows = [
                [entry.get("value"), entry.get("count")]
                for entry in (reply or {}).get("values") or []
            ]
            difference = first_difference(expect["rows"], got_rows, bool(expect.get("ordered")))
            if difference is not None:
                problems.append(
                    Problem(
                        "values",
                        describe_rows(expect["rows"]) + " of [value, count]",
                        describe_rows(got_rows),
                        "first difference   " + difference,
                    )
                )
            problems += self._forbidden_rows(expect, got_rows)
        if kind == "values" and expect.get("rows") is None and expect.get("must_not_return"):
            got_rows = [
                [entry.get("value"), entry.get("count")]
                for entry in (reply or {}).get("values") or []
            ]
            problems += self._forbidden_rows(expect, got_rows)
        if kind == "contract":
            problems += self._contract(expect, reply)
        return problems

    @staticmethod
    def _names(expect: dict, reply: Any) -> list[Problem]:
        names = expect.get("names")
        if not names:
            return []
        listed = [
            entry.get("name")
            for entry in (reply or {}).get("entries") or []
            if isinstance(entry, dict)
        ]
        problems: list[Problem] = []
        if names.get("exactly") is not None and sorted(listed) != sorted(names["exactly"]):
            problems.append(
                Problem(
                    "names",
                    "exactly " + ", ".join(sorted(names["exactly"]))
                    if names["exactly"]
                    else "no entry",
                    ", ".join(sorted(map(str, listed))) or "no entry",
                )
            )
        lacking = [name for name in names.get("include") or [] if name not in listed]
        if lacking:
            problems.append(
                Problem("names", "the catalog lists " + ", ".join(lacking), "it does not")
            )
        extra = [name for name in names.get("exclude") or [] if name in listed]
        if extra:
            problems.append(
                Problem("names", "the catalog does not list " + ", ".join(extra), "it does")
            )
        return problems

    @staticmethod
    def _contract(expect: dict, reply: Any) -> list[Problem]:
        """Each row of the contract by semantic_model_id, relation and column. required_by is not
        compared for equality: it must be there and not empty."""
        problems: list[Problem] = []
        got_rows: list[list[Any]] = []
        empty: list[str] = []
        for package in ((reply or {}).get("semantic") or {}).get("packages") or []:
            for resource in package.get("resources") or []:
                for column in resource.get("columns") or []:
                    got_rows.append(
                        [
                            resource.get("semantic_model_id"),
                            resource.get("relation"),
                            column.get("name"),
                        ]
                    )
                    needs = column.get("required_by")
                    if not needs or not all(isinstance(n, str) and ":" in n for n in needs):
                        empty.append(f"{resource.get('semantic_model_id')}.{column.get('name')}")
        if expect.get("rows") is not None:
            difference = first_difference(expect["rows"], got_rows, bool(expect.get("ordered")))
            if difference is not None:
                problems.append(
                    Problem(
                        "contract",
                        describe_rows(expect["rows"]) + " of [semantic_model_id, relation, column]",
                        describe_rows(got_rows),
                        "first difference   " + difference,
                    )
                )
        if empty and isinstance(reply, dict) and "semantic" in reply:
            problems.append(
                Problem(
                    "contract",
                    "required_by not empty on every column, each entry <kind>:<name>",
                    "empty or misshapen on " + ", ".join(empty[:8]),
                )
            )
        return problems

    # ------------------------------------------------------------ what every kind may list
    def _fields(self, expect: dict, out: Outcome, reply: Any = None) -> list[Problem]:
        fields = expect.get("result_fields") or {}
        if not fields:
            return []
        reply = out.reply if reply is None else reply
        if reply is None:
            return [Problem("field", f"{len(fields)} result fields", "no reply to read them from")]
        clock = (out.before, out.after) if out.before and out.after else None
        problems = []
        for path, want in fields.items():
            diff = check_field(reply, path, want, clock)
            if diff is not None:
                problems.append(Problem("field", diff.expected, diff.got, path=diff.path))
        return problems

    def _text(self, expect: dict, out: Outcome) -> list[Problem]:
        """text_contains and text_lacks, read in the text the case asks for: render_text(result), the
        compact default, or with the case's text_include and text_verbose."""
        holds, lacks = expect.get("text_contains") or [], expect.get("text_lacks") or []
        if not holds and not lacks:
            return []
        include, verbose = list(expect.get("text_include") or []), bool(expect.get("text_verbose"))
        text = self.suite.caller.render(out, include, verbose)
        asked = ", ".join(
            ["result"]
            + ([f"include={include}"] if include else [])
            + (["verbose=True"] if verbose else [])
        )
        if text is None:
            return [Problem("text", f"render_text({asked}) as text", out.text_error or "no text")]
        which = "the rendered text" if not (include or verbose) else f"render_text({asked})"
        problems = []
        for piece in holds:
            if str(piece) not in text:
                problems.append(Problem("text", f"{which} holds {piece!r}", "it does not"))
        for piece in lacks:
            if str(piece) in text:
                problems.append(Problem("text", f"{which} does not hold {piece!r}", "it does"))
        return problems

    def _nowhere(self, expect: dict, out: Outcome) -> list[Problem]:
        """Text no field and no rendered text may hold: a value of the connection argument, a table
        name of the renamed copy, a name a caller's view hides that the call did not write, or a
        value of a caller's row condition (never in SQL text, a message or an error)."""
        secrets = expect.get("nowhere_in_reply") or []
        if not secrets:
            return []
        case = self.suite.cases[out.case_id]
        try:
            secrets = [
                str(s) for s in self.suite.warehouse.fill(list(secrets), case.get("dataset"))
            ]
        except Exception as error:  # noqa: BLE001  (a {word} this run cannot fill)
            return [Problem("echo", "the values of nowhere_in_reply", str(error))]
        places = {
            "the reply": json.dumps(out.reply, ensure_ascii=False, default=str)
            if out.reply is not None
            else "",
            "the findings": json.dumps(out.findings, ensure_ascii=False, default=str)
            if out.findings
            else "",
            "the exception's text": str(out.raised) if out.raised is not None else "",
        }
        if out.raised is None or hasattr(out.raised, "report"):
            text = self.suite.caller.render(out)
            if text:
                places["the rendered text"] = text
            # The compact default leaves sections out; verbose prints every one, so the scan reads
            # that text too.
            whole = self.suite.caller.render(out, (), True)
            if whole:
                places["the rendered text with verbose=True"] = whole
        if out.executor is not None:
            places["a statement sent to the executor"] = "\n".join(
                sql for sql, _params in out.executor.calls
            )
        problems = []
        for index, secret in enumerate(secrets):
            for place, text in places.items():
                if secret and secret in text:
                    problems.append(
                        Problem(
                            "echo",
                            f"value {index + 1} of nowhere_in_reply appears nowhere",
                            f"it is in {place}",
                            "the case names text that no field and no rendered "
                            "text may hold: a connection value, a table name, a hidden name the "
                            "call did not write, or a value of a caller's row condition",
                        )
                    )
        return problems

    def _executor(self, case: dict, expect: dict, out: Outcome) -> list[Problem]:
        """What only the executor's own record can show (executor.py)."""
        made = out.executor
        if made is None:
            return []
        problems: list[Problem] = []
        calls = list(made.calls)
        reply = out.reply if isinstance(out.reply, dict) else {}
        dry = bank.is_dry(case) or out.variant == "dry_run"
        if dry and calls:
            problems.append(
                Problem(
                    "executor",
                    "a dry run calls the executor never",
                    f"{len(calls)} statements sent",
                )
            )
        with_values = [sql for sql, params in calls if params]
        if not made.binds() and with_values:
            problems.append(
                Problem(
                    "executor",
                    "no statement with parameters is sent to an executor whose "
                    "supports_parameters is not true",
                    f"{len(with_values)} such statements sent",
                )
            )
        answered = reply.get("verdict") in bank.ANSWERED and not dry
        if answered and not calls:
            problems.append(
                Problem(
                    "executor",
                    "every statement of the call runs through the executor",
                    "an answer, and the executor was never called",
                )
            )
        if answered and (case.get("caller_view") or {}).get("row_conditions") and not with_values:
            problems.append(
                Problem(
                    "executor",
                    "the values of the row condition go in params",
                    "no statement was sent with parameters",
                )
            )
        # What is refused before anything runs sends the executor nothing: an invalid request
        # (timeout_s or query_tag given with an executor), and a list refusal of values under a
        # caller's view ("values empty, total 0, nothing sent").
        refused = expect.get("verdict") == "invalid_request" or "refusal.code" in (
            expect.get("result_fields") or {}
        )
        if refused and calls:
            problems.append(
                Problem(
                    "executor",
                    "a call refused before anything runs sends the executor nothing",
                    f"{len(calls)} statements sent",
                )
            )
        return problems

    def _same_as(self, case: dict, expect: dict, out: Outcome) -> list[Problem]:
        same = expect.get("same_as_case")
        if not same:
            return []
        other_id = same["id"]
        if other_id not in self.suite.cases:
            return [Problem("same as", f"the reply of {other_id}", "no such case")]
        other = self.suite.caller.outcome(other_id)

        def as_reply(made: Outcome) -> Any:
            # A call that raised is compared as {"raised", "findings"}: the kind of exception and
            # the findings it carries (the empty path gives the reply of a path that does not
            # exist). An exception with no findings has [].
            if made.raised is not None:
                return {"raised": type(made.raised).__name__, "findings": made.findings or []}
            return made.reply

        theirs_reply, mine_reply = (None if other.blocked else as_reply(other)), as_reply(out)
        if theirs_reply is None:
            return [
                Problem(
                    "same as",
                    f"the reply of {other_id}",
                    f"that case gave no reply: {other.raised_line()}",
                )
            ]
        if mine_reply is None:
            return [Problem("same as", f"the reply of {other_id}", "no reply")]
        other = dataclasses.replace(other, reply=theirs_reply)
        out = dataclasses.replace(out, reply=mine_reply)
        fields = same.get("fields", "all")
        but = list(same.get("but") or [])
        problems = []
        if fields == "all":
            mine, theirs = without(out.reply, but), without(other.reply, but)
            keys = (
                sorted(set(mine) | set(theirs))
                if isinstance(mine, dict) and isinstance(theirs, dict)
                else []
            )
            for key in keys:
                first, second = theirs.get(key, MISSING), mine.get(key, MISSING)
                if first is MISSING or second is MISSING or not deep_equal(first, second):
                    problems.append(
                        Problem(
                            "same as",
                            f"{key} as in {other_id}: {brief(first, 200)}",
                            brief(second, 200),
                        )
                    )
        else:
            for entry in fields:
                # A path, the same in both replies; or {here, there} where the two replies differ in
                # kind (the metric document against the contract).
                here, there = (
                    (entry["here"], entry["there"]) if isinstance(entry, dict) else (entry, entry)
                )
                path = here if here == there else f"{here} (against {there})"
                first, second = resolve(other.reply, there), resolve(out.reply, here)
                if first is MISSING or second is MISSING or not deep_equal(first, second):
                    problems.append(
                        Problem(
                            "same as",
                            f"{path} as in {other_id}: {brief(first, 200)}",
                            brief(second, 200),
                        )
                    )
        return problems

    def _threads(self, case: dict, out: Outcome) -> list[Problem]:
        if not out.others or out.reply is None:
            return []
        problems = []
        base = without(out.reply, ["time.now"])
        for index, other in enumerate(out.others, start=2):
            if not deep_equal(base, without(other, ["time.now"])):
                keys = [
                    key
                    for key in base
                    if not deep_equal(base.get(key), without(other, ["time.now"]).get(key))
                ]
                problems.append(
                    Problem(
                        "threads",
                        "every thread's reply equal (time.now left out)",
                        f"reply {index} differs in {', '.join(keys[:6])}",
                    )
                )
        return problems


def show_rows(rows: Any, limit: int = 6) -> list[str]:
    if rows is None:
        return ["(no rows)"]
    lines = [show_row(row) for row in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"... {len(rows) - limit} more")
    return lines
