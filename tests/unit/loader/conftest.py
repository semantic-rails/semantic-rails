"""Helpers shared by the loader's the unit tests tests.

Nothing here imports a private name. The helpers are fixtures, because the suite runs with
--import-mode=importlib and a test module cannot import a sibling module.

- `load(files, root="pigeon")`: `load_package_texts`.
- `edit(texts, path, old, new)`: replace one piece of one Pigeon text, failing if the piece is not there,
  so a test never silently loads an unchanged Pigeon.
- `found(result, code)`: the findings of one code."""

from __future__ import annotations

import pytest

GRAPH_CODES = frozenset(
    {
        "bad_key_line",
        "unknown_entity",
        "key_column_count",
        "bad_arrow",
        "route_left_not_model",
        "two_primary_tables",
        "primary_with_valid",
        "role_on_primary",
        "two_plain_keys",
        "role_name_taken",
        "attribute_defined_twice",
        "borrowed_clock_borrowed",
        "borrowed_clock_no_way",
        "borrowed_clock_several_ways",
        "borrowed_clock_not_listed",
        "link_keys_not_held",
        "link_model_ambiguous",
        "link_defined_twice",
        "route_not_one_way",
        "route_names_any",
        "route_over_own_key",
    }
)

FORMAT_CODES = frozenset(
    {
        "repeated_key",
        "yaml_unreadable",
        "file_not_read",
        "tests_not_read",
        "unknown_key",
        "missing_key",
        "bad_value",
        "bad_name",
        "text_too_long",
        "additive_false_gone",
        "allow_unknown",
        "count_takes_nothing",
        "unknown_function",
        "bad_call",
        "unknown_word",
        "like_refused",
        "text_word_letter",
        "time_word",
        "unknown_unit",
        "reserved_word",
        "snapshot_sum",
        "snapshot_bare_statistic",
        "snapshot_count",
        "last_needs_snapshot",
        "snapshot_of_not_held",
        "snapshot_composite_key",
        "snapshot_every_not_clock",
        "unknown_clock",
        "gaps_not_snapshot",
        "empty_not_summable",
        "measure_where_reads_other_table",
        "measure_where_names_entity",
        "count_distinct_key_column",
        "count_distinct_undeclared_column",
        "allow_cannot_widen",
        "derived_reads_derived",
        "derived_not_allowed_here",
        "rollup_not_in_model",
        "rollup_measure_not_summable",
        "raw_column",
        "unknown_name",
        "metric_cycle",
        "name_defined_twice",
        "name_collision",
        "disallowed_name",
        "conversion_needs_primary",
        "route_needed",
        "no_way",
        "forbidden_by_rule",
        "nested_time_function",
        "unsupported",
        "pass_through_metric",
    }
)

# A warning
LATER_CODES = frozenset({"unused_entity", "stranded_sibling_dimensions"})

# A test file's call refused by the Call model
LOAD_CODES = GRAPH_CODES | FORMAT_CODES | LATER_CODES | {"invalid_request"}

# Warnings and the one info finding; unused_entity is a warning
WARNING_CODES = frozenset({"pass_through_metric", "route_needed", "unused_entity"})
INFO_CODES = frozenset({"tests_not_read", "repeated_key_column", "stranded_sibling_dimensions"})

# The `line` row.
NULL_LINE_CODES = frozenset({"file_not_read", "yaml_unreadable", "tests_not_read"})

# "No Pydantic sentence"
PYDANTIC_WORDS = (
    "Input should",
    "Field required",
    "Extra inputs",
    "validation error",
    "type=",
    "pydantic.dev",
)


def _line_of(text: str, needle: str, nth: int = 1) -> int:
    seen = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            seen += 1
            if seen == nth:
                return number
    raise AssertionError(f"test fault: {needle!r} is not in the text {nth} time(s)")


def _edit(texts: dict[str, str], path: str, old: str, new: str) -> str:
    assert path in texts, f"test fault: {path} is not a Pigeon file"
    assert texts[path].count(old) == 1, f"test fault: {old!r} is not in {path} exactly once"
    texts[path] = texts[path].replace(old, new)
    return texts[path]


def _found(result, code: str) -> list:
    return [f for f in result.findings if f.code == code]


def _has(result, code: str, file: str, line: int | None) -> bool:
    return any(f.code == code and f.file == file and f.line == line for f in result.findings)


@pytest.fixture
def load():
    from semantic_rails.loader import load_package_texts

    def run(files, root: str = "pigeon"):
        return load_package_texts(files, root=root)

    return run


@pytest.fixture
def edit():
    return _edit


@pytest.fixture
def line_of():
    return _line_of


@pytest.fixture
def found():
    return _found


@pytest.fixture
def has():
    return _has


def where(result) -> list[tuple]:
    """What a failed assertion prints: every finding as (code, file, line)."""
    return [(f.code, f.file, f.line) for f in result.findings]


@pytest.fixture
def show():
    return where


@pytest.fixture(scope="session")
def codes():
    """The code lists, as one namespace."""
    import types

    return types.SimpleNamespace(
        load=LOAD_CODES,
        warning=WARNING_CODES,
        info=INFO_CODES,
        null_line=NULL_LINE_CODES,
        pydantic_words=PYDANTIC_WORDS,
    )


@pytest.fixture
def well_formed(codes):
    """A severity that matches the code; a file that is a key of `files`, or, for `tests_not_read`, the
    folder `tests` (one finding, on the folder); A `problem` and a `fix` that are not empty and hold
    no Pydantic wording."""

    def check(finding, files) -> None:
        assert finding.code in codes.load, finding.code
        if finding.code in codes.info:
            assert finding.severity == "info", (finding.code, finding.severity)
        elif finding.code in ("pass_through_metric", "unused_entity"):  # always a warning
            assert finding.severity == "warning", (finding.code, finding.severity)
        elif (
            finding.code != "route_needed"
        ):  # route_needed is a warning on a measure, an error on a metric
            assert finding.severity == "error", (finding.code, finding.severity)
        if finding.code == "tests_not_read":  # Its file is the folder, not a key of files
            assert finding.file == "tests", finding.file
        else:
            assert finding.file in files, (finding.code, finding.file)
        if finding.line is None:
            assert finding.code in codes.null_line, (finding.code, finding.file)
        else:
            assert isinstance(finding.line, int) and finding.line >= 1, (finding.code, finding.line)
        assert finding.problem.strip(), finding.code
        assert finding.fix.strip(), finding.code
        for word in codes.pydantic_words:
            assert word not in finding.problem, (finding.code, word)
            assert word not in finding.fix, (finding.code, word)

    return check
