"""Cached parsing, diagnostics and warehouse validation."""

from __future__ import annotations

import functools
import re
from typing import Any

import pyparsing as pp

from ..sql_identifiers import holds_a_variable
from .forms import _OLD_FOR_ENTRIES, _PARSERS
from .literals import _fail
from .printer import print_tree
from .trees import CallNode, Form, GrammarError, Lit, Reference, Tree, _tree_depth, _walk
from .words import (
    _DIFF_UNITS,
    _DIFF_UNITS_DROPPED,
    _FORM_SHAPES,
    _IDENT,
    _MAX_DEPTH,
    _MAX_TREE_DEPTH,
    _NO_CALLS,
    _NO_DECIMAL_CAST,
    _ROW_CALL_FORMS,
    GRAINS,
)

# ---------------------------------------------------------------- reading a text the grammar refuses
_NOT_ADDITIVE = re.compile(r",\s*not\s+additive\b")
_TIME_WORDS = re.compile(  # each word is read once, from its start
    r"(?<![A-Za-z0-9_])("
    + _IDENT
    + r")\s+(year to date|quarter to date|month to date|running total"
    r"|(?:last|previous|prior|this) (?:day|week|month|quarter|year))\b"
)
_SQL_WORDS = re.compile(r"\b(case|when|then|else|end|select|from|join|group|having|union)\b", re.I)
_TIME_WORD_FIX = {
    "year to date": "ytd",
    "quarter to date": "qtd",
    "month to date": "mtd",
    "running total": "running",
}


def _diagnose(text: str, form: str, position: int, warehouse: str | None = None) -> GrammarError:
    """The one code that says why `text` is not of `form`, for a text no rule of the grammar read."""
    if form == "for_entry" and re.search(r"\bwith\s+(?:not\s+)?any\s*\(", text):
        return GrammarError(
            "unknown_word",
            "any() in a for entry is read in a call only.",
            "test a measure that counts the members, such as account with (users where "
            "country = 'US') > 0",
            text,
            position,
        )
    if form in ("for_entry", "call_for_entry"):
        rewritten = _rewritten_for_entry(text)
        if rewritten is not None:
            return GrammarError(
                "unknown_word",
                "In a for entry a where on the measure stands inside brackets with it, and a "
                "measure with no where stands without brackets.",
                rewritten,
                text,
                position,
            )
    if _NOT_ADDITIVE.search(text):
        return GrammarError(
            "unknown_word",
            "Additivity is not written in a line; it follows from the function and from allow:.",
            "remove ', not additive' and write allow: with the operations that stay allowed, "
            "leaving out sum",
            text,
            _NOT_ADDITIVE.search(text).start(),  # type: ignore[union-attr]
        )
    time_word = _TIME_WORDS.search(text)
    if time_word:
        name, words = time_word.group(1), time_word.group(2)
        function = _TIME_WORD_FIX.get(words, "previous")
        return GrammarError(
            "time_word",
            f"'{words}' after a name is English, not the grammar; time words are functions.",
            f"{function}({name})",
            text,
            time_word.start(2),
        )
    if _SQL_WORDS.search(text) and form in (
        "row_value",
        "measure_line",
        "condition",
        "call_formula",
        "metric_line",
    ):
        return GrammarError(
            "unknown_word",
            "SQL text is not in the grammar.",
            "write a row value in the grammar; a CASE is if(condition, a, b), such as "
            "if(plan = 'free', 'free', 'paid')",
            text,
            _SQL_WORDS.search(text).start(),  # type: ignore[union-attr]
        )
    if form in ("key_line", "key_columns"):
        problem = (
            "Columns of one key are joined by +, not by a comma."
            if form == "key_columns" and "," in text
            else "The text does not read as the form of a key."
        )
        return GrammarError("bad_key_line", problem, _FORM_SHAPES[form], text, position)
    if form in ("link_key", "route_key"):
        return GrammarError(
            "bad_arrow",
            "The text does not read as two names with an arrow between them.",
            _FORM_SHAPES[form],
            text,
            position,
        )
    if form == "row_condition" and not re.search(r":" + _IDENT, text):
        return GrammarError(
            "unknown_word",
            "A row condition compares a name with a :parameter, never with a value written in it.",
            _FORM_SHAPES["row_condition"],
            text,
            position,
        )
    if form != "row_condition" and re.search(r"(?<![\w'])" + r":" + _IDENT, text):
        return GrammarError(
            "unknown_word",
            "A :parameter is read only in a caller's row condition.",
            "write the value itself, such as region = 'EU'",
            text,
            position,
        )
    word = re.match(_IDENT, text[position:])
    if (
        word
        and word.group(0) in {*GRAINS, "by", "where", "as"}
        and form in ("row_value", "reference")
    ):
        quoted = word.group(0).upper() if warehouse == "snowflake" else word.group(0)
        return GrammarError(
            "reserved_word",
            f"{word.group(0)} is a word of the grammar; a column of that name is written in double quotes.",
            f'write "{quoted}", or give the column another name with derived:',
            text,
            position,
        )
    shown = text[position : position + 20].strip() or "the end of the text"
    return GrammarError(
        "unknown_word",
        f"The grammar cannot read the text at {shown!r}.",
        _FORM_SHAPES[form],
        text,
        position,
    )


def _rewritten_for_entry(text: str) -> str | None:
    """The entry in the accepted form, when `text` is an older spelling that is refused."""
    try:
        old = _OLD_FOR_ENTRIES.parse_string(text, parse_all=True)[0]
    except pp.ParseBaseException:
        return None
    return print_tree(old)


def _depth(text: str) -> int:
    depth = deepest = 0
    for char in text:
        if char == "(":
            depth += 1
            deepest = max(deepest, depth)
        elif char == ")":
            depth -= 1
    return deepest


# ---------------------------------------------------------------- the entry functions
def parse(text: str, form: Form, *, warehouse: str | None = None) -> Tree:
    """Read `text` as `form`. Raises GrammarError and nothing else.

    A text read once is not read again: the tree is kept (a tree is frozen, so one tree may
    serve every caller), so a catalog that asks the router one question per table and name
    parses each name once. A text that does not read is read again each
    time, to raise its own error. Texts of a definition's or a name's length are kept by the
    thousand; a longer text (a call's long `where`) only among the last few, so a long-running
    server fed long calls holds little."""
    if not isinstance(text, str):
        return _parse_once.__wrapped__(text, form, warehouse)
    if len(text) <= _SHORT_TEXT:
        return _parse_once(text, form, warehouse)
    return _parse_long(text, form, warehouse)


_SHORT_TEXT = 500


@functools.lru_cache(maxsize=16384)
def _parse_once(text: str, form: Form, warehouse: str | None) -> Tree:
    if form not in _PARSERS:
        raise GrammarError(
            "unknown_word", f"{form} is not a form of the grammar.", ", ".join(_PARSERS), text, 0
        )
    if not text.strip():
        raise GrammarError("unknown_word", "The text is empty.", _FORM_SHAPES[form], text, 0)
    newline = re.search(r"[\r\n]", text)
    if newline:
        raise GrammarError(
            "unknown_word",
            "A definition is one line of text.",
            _FORM_SHAPES[form],
            text,
            newline.start(),
        )
    if _depth(text) > _MAX_DEPTH:
        raise GrammarError(
            "unknown_word",
            f"The text nests brackets more than {_MAX_DEPTH} deep.",
            "write it with fewer brackets, or name its parts as metrics",
            text,
            text.find("(" * 2),
        )
    try:
        tree = _PARSERS[form].parse_string(text, parse_all=True)[0]
    except GrammarError as fault:
        if warehouse == "snowflake" and fault.code == "reserved_word":
            fix = re.sub(r'"([a-z_]+)"', lambda m: f'"{m.group(1).upper()}"', fault.fix)
            raise GrammarError(fault.code, fault.problem, fix, fault.text, fault.position) from None
        raise
    except pp.ParseBaseException as error:
        raise _diagnose(text, form, error.loc, warehouse) from None
    except RecursionError:
        raise GrammarError(
            "unknown_word", "The text nests too deeply to read.", _FORM_SHAPES[form], text, 0
        ) from None
    if _tree_depth(tree) > _MAX_TREE_DEPTH:
        raise GrammarError(
            "unknown_word",
            f"The text chains more than {_MAX_TREE_DEPTH} operators or calls, one inside the other.",
            "write it in shorter parts, and name the parts as metrics",
            text,
            0,
        )
    if text.count(".") >= _MAX_TREE_DEPTH and any(
        isinstance(node, Reference) and len(node.steps) > _MAX_TREE_DEPTH for node in _walk(tree)
    ):
        raise GrammarError(
            "unknown_word",
            f"A name in the text has more than {_MAX_TREE_DEPTH} steps.",
            "write the shortest way to it, such as account.owner.country",
            text,
            0,
        )
    if warehouse is not None:
        _check_warehouse(tree, warehouse, text)
    return tree


_parse_long = functools.lru_cache(maxsize=256)(_parse_once.__wrapped__)


def _check_warehouse(tree: Any, warehouse: str, text: str) -> None:
    """A call the package's warehouse cannot take is bad_call at load; a name it reads as a
    variable is bad_name."""
    for node in _walk(tree):
        if isinstance(node, Reference):
            for step in node.steps:
                if holds_a_variable(step.name, warehouse):
                    _fail(
                        "bad_name",
                        f'"{step.name}" holds ${{, and {warehouse} reads ${{...}} in a statement as a '
                        "variable, so no statement can name the column.",
                        "give the column another name in a view of the warehouse, and read the view",
                        text,
                        max(text.find(step.name), 0),
                    )
        if not isinstance(node, CallNode) or node.name == "now":
            continue
        where = max(text.find(node.name + "("), 0)
        first, last = node.args[0], node.args[-1]
        quoted_first = str(first.value) if isinstance(first, Lit) else ""
        quoted_last = str(last.value) if isinstance(last, Lit) else ""
        if node.name in _NO_CALLS.get(warehouse, ()):
            _fail(
                "bad_call",
                f"{node.name}(...) is not available on {warehouse}.",
                _ROW_CALL_FORMS[node.name] + f"; not on {warehouse}",
                text,
                where,
            )
        if node.name == "date_diff" and quoted_first in _DIFF_UNITS_DROPPED.get(warehouse, ()):
            kept = [u for u in _DIFF_UNITS if u not in _DIFF_UNITS_DROPPED[warehouse]]
            _fail(
                "bad_call",
                f"{warehouse} cannot count {quoted_first}s between two dates the portable way.",
                f"date_diff('<unit>', start, end), the unit one of {', '.join(kept) or 'none on ' + warehouse}",
                text,
                where,
            )
        if (
            node.name == "cast"
            and quoted_last.startswith("decimal")
            and warehouse in _NO_DECIMAL_CAST
        ):
            _fail(
                "bad_call",
                f"{warehouse}'s cast cannot hold a decimal to a precision and scale.",
                "cast(x, '<type>'), the type one of 'double', 'integer', 'bigint', 'varchar'",
                text,
                where,
            )
