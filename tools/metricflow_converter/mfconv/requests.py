"""Turns a MetricFlow request into a query call on the converted package.

The answer is `{"call": ..., "columns": {MetricFlow's column: the engine's}, "notes": [...]}`, or a
reason why no call gives the same rows.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from .build import MOVING_VERSIONS, RANK, Builder, Result, whole_periods
from .reading import Filter, Ref, group_by_item
from .sqlexpr import GRAINS, Untranslatable, cond_text, walk

ALL_TIME = (dt.date(2000, 1, 1), dt.date(2040, 12, 31))  # MetricFlow's own bounds for an open end
EVERY_ROW = 1_000_000  # a call without a limit answers 50 rows; a request without one answers all


def period_start(day: dt.date, grain: str) -> dt.date:
    if grain == "week":
        return day - dt.timedelta(days=day.weekday())
    if grain == "month":
        return day.replace(day=1)
    if grain == "quarter":
        return day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1)
    return day.replace(month=1, day=1) if grain == "year" else day


def period_end(day: dt.date, grain: str) -> dt.date:
    start = period_start(day, grain)
    if grain == "day":
        return start
    ahead = start + dt.timedelta(days={"week": 7, "month": 31, "quarter": 100, "year": 370}[grain])
    return period_start(ahead, grain) - dt.timedelta(days=1)


def _day(value: Any) -> dt.date | None:
    if value is None:
        return None
    if not isinstance(value, dt.date):
        value = dt.datetime.fromisoformat(str(value))
    if isinstance(value, dt.datetime):
        if value.time() != dt.time(0):
            raise Untranslatable("a start or end with a time of day: a call's window is whole days")
        return value.date()
    return value


class RequestConverter:
    def __init__(self, builder: Builder) -> None:
        self.builder = builder
        self.custom = builder.manifest.custom_grains

    def convert(self, request: dict[str, Any]) -> dict[str, Any]:
        notes: list[str] = []
        names = [str(m).lower() for m in request.get("metrics") or []]
        if not names:
            raise Untranslatable("a request with no metric")
        results = [self._result(name) for name in names]
        leaves = list(
            dict.fromkeys((agg.path, host.name) for r in results for agg, host in r.leaves)
        )
        places = [
            next((a, h) for r in results for a, h in r.leaves if (a.path, h.name) == leaf)
            for leaf in leaves
        ]
        self.places = places
        self.columns: dict[str, str] = {}
        items = [group_by_item(str(item), self.custom) for item in request.get("group_by") or []]
        timed = [t for r in results for t in r.time]
        spine = any(r.spine for r in results)
        self.versioned = (
            False  # whether a grouping or a filter reads an attribute that changes over time
        )
        grain, by, by_time = self._grouping(items, bool(timed) or spine)
        self._times(results, grain, by_time, notes)

        call: dict[str, Any] = {"metrics": [r.name for r in results]}
        for name, result in zip(names, results, strict=True):
            self.columns[name] = result.name
        if by:
            call["by"] = by
        where, cohorts, trees = self._where(request.get("where"), bool(timed), notes, places)
        if where:
            call["where"] = where
        if cohorts:
            call["for"] = cohorts
        time = self._time(request, grain, notes)
        if self.versioned and any(t[0] != "share" for t in timed):
            raise Untranslatable(
                f"an attribute that changes over time beside a metric that moves along the clock: {MOVING_VERSIONS}"
            )
        checks = self._checks(results, trees, grain, time, notes)
        moving = any(t[0] in ("rolling", "running", "to_date", "previous") for t in timed)
        if grain:
            time["grain"] = grain
            if moving and len({host.table for _, host in places}) > 1:
                raise Untranslatable(
                    "a metric that moves along the clock, over two tables: with `fill: zero` the engine (0.4.3) ends the answer on the last day of the table that "
                    "ends first, and can lose a group whose rows end earlier; without it, it loses periods with no row. Ask for each table by itself"
                )
            if moving or spine:
                time["fill"] = "zero"
                self._empty_periods(request, call, results, moving, spine, by, notes)
        if (
            (grain or by)
            and "having" not in call
            and any(
                own or (a.semi_additive and a.semi_additive[2])
                for r in results
                for a, _, own in r.balances
            )
        ):
            self._drop_blank_rows(call, results, notes)
        if len(results) > 1 and any(
            a.agg == "count_distinct" for r in results for a, _ in r.leaves
        ):
            notes.append("a distinct count of no rows is 0 in the engine and blank in MetricFlow")
        if time:
            call["time"] = time
        order = self._order(request.get("order_by") or [], items)
        if order:
            call["order"] = order
        call["limit"] = int(request["limit"]) if request.get("limit") else EVERY_ROW
        return {
            "call": call,
            "columns": dict(self.columns),
            "notes": list(dict.fromkeys(notes)),
            "checks": checks,
        }

    # ------------------------------------------------------------------------ parts
    def _empty_periods(
        self,
        request: dict[str, Any],
        call: dict[str, Any],
        results: list[Result],
        moving: bool,
        spine: bool,
        by: list[str],
        notes: list[str],
    ) -> None:
        """What `fill: zero` lists and what MetricFlow lists, period by period."""
        zeros = [r for r in results if r.lists_zero]
        if request.get("start") is None and request.get("end") is not None and (zeros or spine):
            raise Untranslatable(
                "a metric that is listed where it has no row, with an end and no start: the engine would list every period since 2000"
            )
        if spine and by:
            raise Untranslatable(
                "join_to_timespine with a grouping: MetricFlow adds one row with a blank group for each empty period, "
                "the engine a row for each group in each period"
            )
        for result in zeros:
            if (
                any(t[0] != "share" for t in result.time)
                and result.phantom_zero
                and result.computed
            ):
                raise Untranslatable(
                    f"{result.name} calculates with a distinct count over time: with `fill: zero` the engine reads 0 in a period with no row, "
                    "where MetricFlow has a blank and so a blank result"
                )
            if any(t[0] == "previous" for t in result.time):
                if request.get("start") is None:
                    raise Untranslatable(
                        f"{result.name} looks back at a value that reads 0 where it is empty: in the first periods with data MetricFlow reads that 0 and "
                        "the engine a blank. Ask with a start after them"
                    )
                notes.append(
                    f"{result.name} is right where the period it looks back at lies after the first row of the table; before that the engine reads a blank and MetricFlow 0"
                )
        if spine:
            notes.append(
                "MetricFlow lists the whole time spine, or the whole range asked for; the engine starts at the first day with data if no range is asked"
            )
        else:
            # The engine pairs every period with every group. MetricFlow lists a pair only where it read a row for it.
            self._drop_blank_rows(call, results, notes)
        if moving and zeros:
            notes.append("the engine also lists 0 for a period or group whose window holds no row")
        notes.append(
            "MetricFlow goes on to the end of the time spine; the engine stops at the last day with data, over two tables that of the table that ends first"
        )

    @staticmethod
    def _drop_blank_rows(call: dict[str, Any], results: list[Result], notes: list[str]) -> None:
        call["having"] = [" or ".join(dict.fromkeys(f"{r.name} is not null" for r in results))]
        notes.append(
            "a period or group where every metric is blank is left out, and MetricFlow lists some of those"
        )

    def _result(self, name: str) -> Result:
        if name not in self.builder.metrics:
            raise Untranslatable(f"the metric {name}, which the manifest does not define")
        result = self.builder.results.get(name)
        if result is None:
            raise Untranslatable(
                f"the metric {name} is left out of the package: {self.builder.failed[name]}"
            )
        return result

    def _base_grain(self) -> str:
        """The finest grain every measure of the request has: MetricFlow's default for metric_time."""
        grains = [h.source.dimension(a.clock).grain or "day" for a, h in self.places]  # type: ignore[union-attr, arg-type]
        return max((g if g in RANK else "day" for g in grains), key=lambda g: RANK[g])

    def _grouping(self, items: list[Ref], moving: bool) -> tuple[str | None, list[str], bool]:
        """The call's grain and `by`, and whether a second grain of the clock is asked."""
        base = self._base_grain()
        metric_time = [
            (i, i.grain or base) for i in items if i.name == "metric_time" and not i.links
        ]
        if moving and not metric_time:  # the clock by its own name is the same column
            metric_time = [
                (i, i.grain or base)
                for i in items
                if i not in [m for m, _ in metric_time] and self._is_clock(i)
            ]
        for _, asked in metric_time:
            if asked not in GRAINS:
                raise Untranslatable(f"the grain {asked}: the engine's grains are day to year")
        grain = min((g for _, g in metric_time), key=lambda g: RANK[g]) if metric_time else None
        by: list[str] = []
        second = False
        used = False
        for item in items:
            own = next((g for i, g in metric_time if i is item), None)
            if own is not None and own == grain and not used:
                used = True
                self.columns[self._output(item, own)] = own
                continue
            if own is not None:
                second = True
                item = Ref("dimension", item.links, item.name, own)
            elif self._is_clock(item):
                second = True
            text, shown = self._text(item)
            by.append(text)
            self.columns[self._output(item, shown)] = text
        return grain, by, second

    def _is_clock(self, item: Ref) -> bool:
        try:
            found = [
                (self.builder.resolve(item, host, agg.clock), agg) for agg, host in self.places
            ]
        except Untranslatable:
            return False
        return all(
            not t.path and t.dimension is not None and t.dimension.name == agg.clock
            for t, agg in found
        )

    @staticmethod
    def _output(item: Ref, grain: str | None) -> str:
        return "__".join((*item.links, item.name, *((grain,) if grain else ())))

    def _text(self, item: Ref) -> tuple[str, str | None]:
        """The engine's name for one item, the same for every measure of the request."""
        ways: list[list[str]] = []
        grain = None
        for agg, host in self.places:
            target = self.builder.resolve(item, host, agg.clock)
            grain = target.grain
            self.versioned = self.versioned or bool(target.path and target.owner.valid)
            ways.append(self.builder.ways(target))
        common = [way for way in ways[0] if all(way in other for other in ways[1:])]
        if not common:
            raise Untranslatable(
                f"{item.written} is written {' and '.join(sorted({w[0] for w in ways}))} for the metrics of this request, and a call has one name for it"
            )
        return common[0], grain

    def _times(
        self, results: list[Result], grain: str | None, second: bool, notes: list[str]
    ) -> None:
        for result in results:
            if result.time and second:
                raise Untranslatable(
                    f"{result.name} moves along the clock, and the request groups by the clock a second time"
                )
            for item in result.time:
                kind = item[0]
                if kind == "share":
                    if item[1] != grain:
                        raise Untranslatable(
                            f"{result.name} is a share of the total {'by ' + item[1] if item[1] else 'of the whole answer'}; at this grain the engine takes another total"
                        )
                    continue
                if grain is None:
                    raise Untranslatable(
                        f"{result.name} moves along the clock, and the engine reads it by a time grain only"
                    )
                if kind == "previous":
                    if whole_periods(item[2], item[1], grain) is None:
                        raise Untranslatable(
                            f"{result.name} looks back {item[1]} {item[2]}, which is no whole number of {grain}s; the engine refuses it at this grain"
                        )
                    continue
                if kind == "rolling" and whole_periods(item[2], item[1], grain) is None:
                    raise Untranslatable(
                        f"{result.name} has a window of {item[1]} {item[2]}, which is no whole number of {grain}s; the engine refuses it at this grain"
                    )
                base, agg = item[-2], item[-1]
                if kind == "to_date" and grain == "week":
                    raise Untranslatable(
                        f"{result.name} by week: a week can hold the start of a new {item[1]}"
                    )
                if kind == "to_date" and RANK[grain] > RANK[item[1]]:
                    raise Untranslatable(
                        f"{result.name} by {grain}: the window starts anew inside the period"
                    )
                if grain != base and agg != "last":
                    raise Untranslatable(
                        f"{result.name} by {grain}: MetricFlow shows the {agg} value of the period and the engine the last one"
                    )
        if grain:
            for agg, host in self.places:
                column = self.builder._clock_column(host.source, host.source.dimension(agg.clock))  # type: ignore[arg-type]
                if column and not self.builder.evidence.has(host.source, column, "not_null"):
                    notes.append(
                        f"a row of {host.source.name} with no {agg.clock} makes a blank period in MetricFlow; the engine leaves it out"
                    )

    def _checks(
        self,
        results: list[Result],
        trees: list[Any],
        grain: str | None,
        time: dict[str, Any],
        notes: list[str],
    ) -> list[str]:
        """For each balance under a filter, a query that shows whether both tools read the same day."""
        found = []
        window = (
            (self._first_read(results, dt.date.fromisoformat(time["from"])).isoformat(), time["to"])
            if "from" in time
            else None
        )
        for agg, host, own in {
            (b[0].path, b[1].name, b[2]): b for r in results for b in r.balances
        }.values():
            if agg.semi_additive and agg.semi_additive[2]:
                continue  # read per member, after the call's own filter, in both tools
            if own or trees:
                found.append(
                    self.builder.closing_day_check(agg, host, [*own, *trees], grain, window)
                )
                notes.append(
                    "MetricFlow filters and then finds the closing day; the engine finds the closing day of the whole table. "
                    "They agree when the query under `check` returns no row"
                )
        return found

    @staticmethod
    def _first_read(results: list[Result], start: dt.date) -> dt.date:
        """The first day a call reads: before its window when a metric looks back."""
        first = start
        for kind, *rest in (t for r in results for t in r.time):
            if kind == "share":
                continue
            if kind != "previous":
                return ALL_TIME[0]
            count, unit = rest
            if unit in ("day", "week"):
                back = start - dt.timedelta(days=count * (7 if unit == "week" else 1))
            else:
                months = (
                    start.year * 12
                    + start.month
                    - 1
                    - count * {"month": 1, "quarter": 3, "year": 12}[unit]
                )
                back = dt.date(months // 12, months % 12 + 1, 1)
            first = min(first, back)
        return first

    def _where(
        self, value: Any, moving: bool, notes: list[str], places: list[Any]
    ) -> tuple[list[str], list[str], list[Any]]:
        texts = [value] if isinstance(value, str) else list(value or [])
        filters = [Filter(str(t), "") for t in texts]
        rows, cohorts = self.builder.split(filters)
        found = Result("")
        where: list[str] = []
        for tree, _ in rows:
            for part in walk(tree):
                if (
                    moving
                    and part.kind == "ref"
                    and (part[0].name == "metric_time" or self._is_clock(part[0]))
                ):
                    raise Untranslatable(
                        "a filter on the clock beside a metric that moves along it: use start and end"
                    )
            names = self.builder.shared_names(tree, places)
            each = {
                cond_text(self.builder.condition(tree, host, agg.clock, "call", found, names))
                for agg, host in places
            }
            if len(each) > 1:
                raise Untranslatable(
                    "a filter whose names differ between the tables of the request: "
                    + " / ".join(sorted(each))
                )
            where += each
        self.versioned = self.versioned or found.versioned
        hosts = [host for _, host in places]
        entries = [self.builder.cohort(tree, hosts, found) for tree, _ in cohorts]
        if where or entries:
            for agg, _ in places:
                if agg.semi_additive and entries:
                    raise Untranslatable("a Metric(...) filter on a balance read on a closing day")
        notes += [text for _, text in found.notes]
        return list(dict.fromkeys(where)), entries, [tree for tree, _ in rows]

    def _time(self, request: dict[str, Any], grain: str | None, notes: list[str]) -> dict[str, Any]:
        start, end = _day(request.get("start")), _day(request.get("end"))
        if start is None and end is None:
            return {}
        unit = grain or self._base_grain()
        first, last = period_start(start or ALL_TIME[0], unit), period_end(end or ALL_TIME[1], unit)
        if (start, end) != (first, last) and start and end:
            notes.append(f"MetricFlow widens the range to whole {unit}s: {first} to {last}")
        return {"from": first.isoformat(), "to": last.isoformat()}

    def _order(self, wanted: list[Any], items: list[Ref]) -> list[str]:
        order = []
        for entry in wanted:
            text = str(entry).lower()
            down = text.startswith("-")
            name = text.lstrip("-")
            column = self.columns.get(name)
            if column is None:
                shown = [c for m, c in self.columns.items() if m.rsplit("__", 1)[0] == name]
                column = shown[0] if len(shown) == 1 else None
            if column is None:
                raise Untranslatable(f"the order {entry}, which is no column of the request")
            order.append(f"{column} {'desc' if down else 'asc'}")
        return order


def convert_requests(builder: Builder, requests: dict[str, Any]) -> dict[str, Any]:
    """`requests.yml` as `calls.yml`: the call, and the engine's column for each column asked."""
    converter = RequestConverter(builder)
    calls: dict[str, Any] = {}
    for name, request in requests.items():
        if "not_expressible" in request:
            calls[name] = {
                "not_expressible": "MetricFlow has no request for it: "
                + " ".join(str(request["not_expressible"]).split())
            }
            continue
        try:
            found = converter.convert(request)
        except Untranslatable as error:
            calls[name] = {"not_expressible": str(error)}
            continue
        wanted = request.get("columns") or {c: c for c in found["columns"]}
        missing = sorted(set(wanted) - set(found["columns"]))
        if missing:
            calls[name] = {
                "not_expressible": f"the request names the column {', '.join(missing)}, which it does not return"
            }
            continue
        calls[name] = {
            "call": found["call"],
            "columns": {found["columns"][c]: q for c, q in wanted.items()},
        }
        if found["notes"]:
            calls[name]["note"] = "; ".join(found["notes"])
        if found["checks"]:
            calls[name]["check"] = found["checks"]
    return calls
