"""A parser for the SQL expressions MetricFlow YAML carries, and their translation to the engine's
closed one-line grammar.

The parser reads a scalar SQL expression into a small tree. Two translations read the tree:

- `row_value` writes a value over one table's columns.
- `is_true` / `is_false` write a condition. SQL has three truth values and keeps a row only where the
  test is TRUE; the engine's grammar has two (`!=`, `not` and `not in` keep blank rows). So a test is
  never copied: `is_true(P)` is the engine condition that holds exactly where SQL says TRUE.

Anything the grammar has no exact form for raises `Untranslatable` with the reason.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

GRAINS = ("day", "week", "month", "quarter", "year")

# The engine's reserved words (semantic_rails._grammar.words.RESERVED). A test compares the two.
_WORDS = """
    where by as per and or not in is null true false with within across over contains
    starts_with ends_with like ilike abs ceil ceiling floor exp ln sqrt log round power
    coalesce nullif concat length lower upper trim replace substr substring date_diff
    date_trunc date_add cast if count count_distinct sum avg min max median percentile last
    first ytd qtd mtd running previous rolling share conversion day week month quarter year
"""
RESERVED = frozenset(_WORDS.split())


class Untranslatable(Exception):
    """The reason in plain words, for the report."""


@dataclass(frozen=True)
class Node:
    kind: str
    args: tuple[Any, ...] = ()

    def __getitem__(self, index: int) -> Any:
        return self.args[index]


def N(kind: str, *args: Any) -> Node:
    return Node(kind, args)


# ------------------------------------------------------------------------------------- the lexer
_TOKEN = re.compile(
    r"""\s*(?:
      (?P<comment>--[^\n]*|/\*.*?\*/)
    | (?P<num>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
    | (?P<str>'(?:[^']|'')*')
    | (?P<quoted>"(?:[^"]|"")+")
    | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<op>::|\|\||<>|!=|<=|>=|==|//|\*\*|[-+*/%(),.<>=\[\]])
    )""",
    re.X | re.S,
)


def _tokens(text: str) -> list[tuple[str, str]]:
    found, at = [], 0
    end = len(text.rstrip())
    while at < end:
        match = _TOKEN.match(text, at)
        if match is None:
            raise Untranslatable(f"SQL the converter cannot read at {text[at : at + 20].strip()!r}")
        at = match.end()
        kind = match.lastgroup or ""
        if kind != "comment":
            found.append((kind, match.group(kind)))
    return found


_STOP = {
    "and",
    "or",
    "then",
    "else",
    "end",
    "when",
    "from",
    "as",
    "over",
    "between",
    "in",
    "is",
    "not",
    "like",
    "ilike",
    "select",
    "where",
    "group",
    "order",
    "partition",
    "by",
    "filter",
    "within",
}


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens = _tokens(text)
        self.at = 0

    # -- helpers
    def peek(self, ahead: int = 0) -> tuple[str, str]:
        index = self.at + ahead
        return self.tokens[index] if index < len(self.tokens) else ("end", "")

    def is_word(self, *words: str, ahead: int = 0) -> bool:
        kind, text = self.peek(ahead)
        return kind == "word" and text.lower() in words

    def is_op(self, *ops: str) -> bool:
        kind, text = self.peek()
        return kind == "op" and text in ops

    def take_word(self, *words: str) -> bool:
        if self.is_word(*words):
            self.at += 1
            return True
        return False

    def take_op(self, *ops: str) -> str | None:
        if self.is_op(*ops):
            self.at += 1
            return self.tokens[self.at - 1][1]
        return None

    def need_op(self, op: str) -> None:
        if not self.take_op(op):
            raise Untranslatable(
                f"SQL the converter cannot read: expected {op!r}, found {self.peek()[1]!r}"
            )

    def need_word(self, word: str) -> None:
        if not self.take_word(word):
            raise Untranslatable(
                f"SQL the converter cannot read: expected {word}, found {self.peek()[1]!r}"
            )

    # -- the grammar, loosest binding first
    def whole(self) -> Node:
        if not self.tokens:
            raise Untranslatable("an empty SQL expression")
        node = self.disjunction()
        if self.peek()[0] != "end":
            raise Untranslatable(f"SQL the converter cannot read at {self.peek()[1]!r}")
        return node

    def disjunction(self) -> Node:
        parts = [self.conjunction()]
        while self.take_word("or"):
            parts.append(self.conjunction())
        return parts[0] if len(parts) == 1 else N("or", *parts)

    def conjunction(self) -> Node:
        parts = [self.negation()]
        while self.take_word("and"):
            parts.append(self.negation())
        return parts[0] if len(parts) == 1 else N("and", *parts)

    def negation(self) -> Node:
        if self.take_word("not"):
            return N("not", self.negation())
        return self.comparison()

    def comparison(self) -> Node:
        left = self.sum()
        while True:
            op = self.take_op("=", "==", "<>", "!=", "<", "<=", ">", ">=")
            if op:
                op = {"==": "=", "<>": "!="}.get(op, op)
                left = N("cmp", op, left, self.sum())
                continue
            if self.take_word("is"):
                negated = self.take_word("not")
                if self.take_word("null"):
                    left = N("isnull", left)
                elif self.take_word("true"):
                    left = N("istrue", left)
                elif self.take_word("false"):
                    left = N("isfalse", left)
                elif self.take_word("distinct"):
                    self.need_word("from")
                    left = N("distinct", left, self.sum())
                else:
                    raise Untranslatable(f"the test IS {self.peek()[1]}")
                left = N("not", left) if negated else left
                continue
            negated = self.is_word("not") and self.is_word(
                "in", "like", "ilike", "between", ahead=1
            )
            if negated:
                self.at += 1
            if self.take_word("in"):
                self.need_op("(")
                items = [self.sum()]
                while self.take_op(","):
                    items.append(self.sum())
                self.need_op(")")
                left = N("in", left, tuple(items))
            elif self.is_word("like", "ilike"):
                word = self.peek()[1].lower()
                self.at += 1
                left = N(word, left, self.sum())
                if self.is_word("escape"):
                    raise Untranslatable("LIKE ... ESCAPE")
            elif self.take_word("between"):
                low = self.sum()
                self.need_word("and")
                left = N("and", N("cmp", ">=", left, low), N("cmp", "<=", left, self.sum()))
            else:
                return left
            if negated:
                left = N("not", left)

    def sum(self) -> Node:
        left = self.product()
        while True:
            op = self.take_op("+", "-", "||")
            if not op:
                return left
            left = N("bin", op, left, self.product())

    def product(self) -> Node:
        left = self.unary()
        while True:
            op = self.take_op("*", "/", "%", "//")
            if not op:
                return left
            left = N("bin", op, left, self.unary())

    def unary(self) -> Node:
        if self.take_op("-"):
            inner = self.unary()
            return (
                N("num", "-" + inner[0])
                if inner.kind == "num" and inner[0][0] != "-"
                else N("neg", inner)
            )
        if self.take_op("+"):
            return self.unary()
        return self.postfix()

    def postfix(self) -> Node:
        node = self.primary()
        while True:
            if self.take_op("::"):
                node = N("cast", node, self.type_name())
            elif self.is_word("at") and self.is_word("time", ahead=1):
                raise Untranslatable("AT TIME ZONE: the engine's grammar converts no time zones")
            elif self.is_op("**", "["):
                raise Untranslatable(f"the SQL operator {self.peek()[1]!r}")
            else:
                return node

    def type_name(self) -> str:
        kind, text = self.peek()
        if kind != "word":
            raise Untranslatable("a cast to a type the converter cannot read")
        self.at += 1
        name = text.lower()
        if name == "double" and self.take_word("precision"):
            pass
        if name in ("timestamp", "time") and self.is_word("with", "without"):
            raise Untranslatable("a cast to a timestamp with a time zone clause")
        if self.take_op("("):
            sizes = [self.peek()[1]]
            self.at += 1
            while self.take_op(","):
                sizes.append(self.peek()[1])
                self.at += 1
            self.need_op(")")
            name += "(" + ",".join(sizes) + ")"
        return name

    def primary(self) -> Node:
        kind, text = self.peek()
        self.at += 1
        if kind == "num":
            return N("num", text)
        if kind == "str":
            return N("str", text[1:-1].replace("''", "'"))
        if kind == "quoted":
            if self.is_op(".", "("):
                raise Untranslatable("a table-qualified column or a quoted function name")
            return N("col", text[1:-1].replace('""', '"'))
        if kind == "op" and text == "(":
            node = self.disjunction()
            self.need_op(")")
            return node
        if kind == "op" and text == "*":
            return N("star")
        if kind != "word":
            raise Untranslatable(
                f"SQL the converter cannot read at {text!r}" if text else "SQL that ends early"
            )
        word = text.lower()
        if word == "null":
            return N("null")
        if word in ("true", "false"):
            return N("bool", word == "true")
        if word == "case":
            return self.case()
        if word == "cast" and self.is_op("("):
            self.at += 1
            inner = self.disjunction()
            self.need_word("as")
            node = N("cast", inner, self.type_name())
            self.need_op(")")
            return node
        if word in ("date", "timestamp") and self.peek()[0] == "str":
            value = self.peek()[1][1:-1]
            self.at += 1
            return N("str", value)
        if word == "interval":
            return self.interval()
        if word in ("select", "exists"):
            raise Untranslatable("a subquery")
        if self.is_op("("):
            return self.call(word)
        if self.is_op("."):
            raise Untranslatable(f"a table-qualified column ({text}.…)")
        if word in _STOP:
            raise Untranslatable(f"SQL the converter cannot read at {text!r}")
        return N("col", text)

    def interval(self) -> Node:
        kind, text = self.peek()
        self.at += 1
        if kind == "str":
            parts = text[1:-1].split()
            if len(parts) == 1 and self.peek()[0] == "word":
                parts.append(self.peek()[1])
                self.at += 1
        elif kind == "num" and self.peek()[0] == "word":
            parts = [text, self.peek()[1]]
            self.at += 1
        else:
            parts = []
        unit = parts[1].lower().rstrip("s") if len(parts) == 2 else ""
        if (
            len(parts) != 2
            or not re.fullmatch(r"-?\d+", parts[0])
            or unit not in ("minute", "hour", *GRAINS)
        ):
            raise Untranslatable("an INTERVAL the converter cannot read")
        return N("interval", int(parts[0]), unit)

    def case(self) -> Node:
        subject = None if self.is_word("when") else self.disjunction()
        branches = []
        while self.take_word("when"):
            test = self.disjunction()
            if subject is not None:
                test = N("cmp", "=", subject, test)
            self.need_word("then")
            branches.append((test, self.disjunction()))
        otherwise = self.disjunction() if self.take_word("else") else N("null")
        self.need_word("end")
        if not branches:
            raise Untranslatable("a CASE with no WHEN")
        return N("case", tuple(branches), otherwise)

    def call(self, name: str) -> Node:
        self.need_op("(")
        distinct = self.take_word("distinct")
        args: list[Node] = []
        if name == "extract":
            raise Untranslatable("EXTRACT(... FROM ...): the engine's grammar has no date part")
        if not self.is_op(")"):
            args.append(self.disjunction())
            while self.take_op(","):
                args.append(self.disjunction())
        self.need_op(")")
        if distinct:
            raise Untranslatable(f"{name}(DISTINCT ...)")
        if self.is_word("filter", "within"):
            raise Untranslatable(f"{name}(...) {self.peek()[1].upper()} (...)")
        node = N("call", name, tuple(args))
        if self.take_word("over"):
            self.need_op("(")
            partition: list[Node] = []
            if self.take_word("partition"):
                self.need_word("by")
                partition.append(self.sum())
                while self.take_op(","):
                    partition.append(self.sum())
            if not self.take_op(")"):
                raise Untranslatable("a window function with ORDER BY or a frame")
            return N("over", node, tuple(partition))
        return node


def parse_sql(text: str) -> Node:
    try:
        return _Parser(text).whole()
    except RecursionError:
        raise Untranslatable("SQL that nests too deeply") from None


def walk(node: Any) -> Any:
    if isinstance(node, Node):
        yield node
        for arg in node.args:
            yield from walk(arg)
    elif isinstance(node, tuple):
        for item in node:
            yield from walk(item)


def columns(node: Node) -> list[str]:
    seen: dict[str, None] = {}
    for part in walk(node):
        if part.kind == "col":
            seen.setdefault(part[0])
    return list(seen)


# ------------------------------------------------------------------------- writing engine text
def quote_text(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise Untranslatable("a text value with a line break")
    return "'" + value.replace("'", "''") + "'"


def column_text(name: str) -> str:
    """A column as the grammar writes it: double quotes where it is a word of the grammar."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and name not in RESERVED:
        return name
    if '"' in name or "\n" in name:
        raise Untranslatable(f"a column named {name!r}")
    return f'"{name}"'


def number_text(text: str) -> str:
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        if re.fullmatch(r"-?\d+\.", text):
            return text[:-1]
        if re.fullmatch(r"-?\.\d+", text):
            return text.replace(".", "0.", 1)
        raise Untranslatable(f"the number {text}, which has an exponent")
    return text


# A condition in engine terms, two-valued. Kept as a tree so brackets are written where needed.
@dataclass(frozen=True)
class Cond:
    op: str  # atom, and, or, not
    parts: tuple[Any, ...]


def atom(text: str) -> Cond:
    return Cond("atom", (text,))


def join(op: str, parts: list[Cond]) -> Cond:
    flat: list[Cond] = []
    for part in parts:
        flat += part.parts if part.op == op else (part,)
    unique = list(dict.fromkeys(flat))
    return unique[0] if len(unique) == 1 else Cond(op, tuple(unique))


def cond_text(cond: Cond, inside: str = "") -> str:
    if cond.op == "atom":
        return cond.parts[0]
    if cond.op == "not":
        return f"not ({cond_text(cond.parts[0])})"
    text = f" {cond.op} ".join(cond_text(part, cond.op) for part in cond.parts)
    return f"({text})" if inside and inside != cond.op else text


_FLIP = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
_OPPOSITE = {"=": "!=", "!=": "=", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
_LITERALS = ("num", "str", "bool")
_CASED = re.compile(r"[^\W\d_]", re.U)


def literal_text(node: Node) -> str:
    if node.kind == "num":
        return number_text(node[0])
    if node.kind == "str":
        return quote_text(node[0])
    return "true" if node[0] else "false"


class Conditions:
    """Writes conditions; `name` gives the engine's name for one side of a comparison, or raises.

    `name(node)` is called with a column, a reference, or an expression that needs a name of its own
    (the grammar compares names, never expressions)."""

    def __init__(self, name: Callable[[Node], str]) -> None:
        self.name = name

    def true(self, node: Node) -> Cond:
        return self._where(node, True)

    def false(self, node: Node) -> Cond:
        return self._where(node, False)

    def _where(self, node: Node, wanted: bool) -> Cond:
        kind = node.kind
        if kind == "not":
            return self._where(node[0], not wanted)
        if kind in ("and", "or"):
            op = kind if wanted else ("or" if kind == "and" else "and")
            return join(op, [self._where(part, wanted) for part in node.args])
        if kind == "cmp":
            return self._comparison(node, wanted)
        if kind == "isnull":
            return atom(f"{self.name(node[0])} is {'' if wanted else 'not '}null")
        if kind == "distinct":
            return self._distinct(node, wanted)
        if kind in ("istrue", "isfalse"):  # never NULL themselves
            inner = self._where(node[0], kind == "istrue")
            return inner if wanted else Cond("not", (inner,))
        if kind == "in":
            return self._in(node, wanted)
        if kind in ("like", "ilike"):
            return self._like(node, wanted)
        if kind in ("col", "ref"):
            return atom(f"{self.name(node)} = {'true' if wanted else 'false'}")
        if kind == "call" and node[0] in ("coalesce", "ifnull") and len(node[1]) == 2:
            inner, default = node[1]
            if default.kind == "bool":
                if default[0] == wanted:  # the blank rows count as `wanted`
                    return Cond("not", (self._where(inner, not wanted),))
                return self._where(inner, wanted)
        if kind == "bool":
            raise Untranslatable("a condition that is the constant TRUE or FALSE")
        raise Untranslatable(f"a condition made of {describe(node)}")

    def _comparison(self, node: Node, wanted: bool) -> Cond:
        op, left, right = node.args
        if left.kind in _LITERALS and right.kind not in _LITERALS:
            left, right, op = right, left, _FLIP[op]
        if left.kind in _LITERALS:
            raise Untranslatable("a comparison of two constants")
        if "null" in (left.kind, right.kind):
            raise Untranslatable("a comparison with NULL, which is never true in SQL")
        op = op if wanted else _OPPOSITE[op]
        name = self.name(left)
        other = literal_text(right) if right.kind in _LITERALS else self.name(right)
        test = [atom(f"{name} {op} {other}")]
        if op == "!=":  # the engine's != keeps blanks, SQL's does not
            test.append(atom(f"{name} is not null"))
            if right.kind not in _LITERALS:
                test.append(atom(f"{other} is not null"))
        return join("and", test)

    def _distinct(self, node: Node, wanted: bool) -> Cond:
        """IS DISTINCT FROM is never NULL. The engine's != keeps blanks, which is what it asks for."""
        left, right = node.args
        if left.kind in (*_LITERALS, "null"):
            left, right = right, left
        if left.kind in (*_LITERALS, "null"):
            raise Untranslatable("a comparison of two constants")
        name = self.name(left)
        if right.kind == "null":
            return atom(f"{name} is {'not ' if wanted else ''}null")
        if right.kind in _LITERALS:
            return atom(f"{name} {'!=' if wanted else '='} {literal_text(right)}")
        other = self.name(right)
        if wanted:
            return join(
                "and",
                [
                    atom(f"{name} != {other}"),
                    join("or", [atom(f"{name} is not null"), atom(f"{other} is not null")]),
                ],
            )
        return join(
            "or",
            [
                atom(f"{name} = {other}"),
                join("and", [atom(f"{name} is null"), atom(f"{other} is null")]),
            ],
        )

    def _in(self, node: Node, wanted: bool) -> Cond:
        name = self.name(node[0])
        items = [item for item in node[1] if item.kind != "null"]
        if len(items) != len(node[1]) and not wanted:
            raise Untranslatable("NOT IN with a NULL in the list, which is never true in SQL")
        if not items or any(item.kind not in _LITERALS for item in items):
            raise Untranslatable("IN with something other than constants")
        listed = ", ".join(literal_text(item) for item in items)
        if wanted:
            return atom(f"{name} in ({listed})")
        return join("and", [atom(f"{name} not in ({listed})"), atom(f"{name} is not null")])

    def _like(self, node: Node, wanted: bool) -> Cond:
        value, pattern = node.args
        if pattern.kind != "str":
            raise Untranslatable("LIKE with a pattern that is not a constant")
        text = pattern[0]
        found = re.fullmatch(r"(%?)([^%_\\]+)(%?)", text)
        if found is None:
            raise Untranslatable(
                f"the LIKE pattern {text!r}: the engine matches a start, an end or a part"
            )
        before, word, after = found.groups()
        if not before and not after:
            if node.kind == "ilike" and _CASED.search(word):
                value, word = N("call", "lower", (value,)), word.lower()
            return self._comparison(N("cmp", "=", value, N("str", word)), wanted)
        if node.kind == "ilike" or not _CASED.search(word):
            if not word.isascii():
                raise Untranslatable(f"the pattern {text!r} has letters beyond ASCII")
            verb = "contains" if before and after else "starts_with" if after else "ends_with"
            name = self.name(value)
            test = f"{name} {verb} {quote_text(word)}"
            if wanted:
                return atom(test)
            return join("and", [atom(f"not {test}"), atom(f"{name} is not null")])
        # LIKE is case-sensitive and the engine's text words are not, so compare exact text.
        size = str(len(word))
        if after and not before:
            part = N("call", "substr", (value, N("num", "1"), N("num", size)))
            return self._comparison(N("cmp", "=", part, N("str", word)), wanted)
        if before and after:
            rest = N(
                "call", "length", (N("call", "replace", (value, N("str", word), N("str", ""))),)
            )
            gone = N("bin", "-", N("call", "length", (value,)), rest)
            return self._comparison(N("cmp", ">", gone, N("num", "0")), wanted)
        raise Untranslatable(
            f"the case-sensitive pattern {text!r}: the engine's ends_with ignores case"
        )


def describe(node: Node) -> str:
    if node.kind == "call":
        return f"{node[0]}(...)"
    return {
        "bin": "arithmetic",
        "case": "a CASE",
        "over": "a window function",
        "null": "NULL",
        "cast": "a cast",
        "num": "a number",
        "str": "a text value",
        "star": "*",
        "interval": "an INTERVAL",
    }.get(node.kind, f"a {node.kind} expression")


_TESTS = (
    "cmp",
    "distinct",
    "and",
    "or",
    "not",
    "isnull",
    "istrue",
    "isfalse",
    "in",
    "like",
    "ilike",
)
_CASTS = {
    "double": "double",
    "float8": "double",
    "int": "integer",
    "integer": "integer",
    "int4": "integer",
    "bigint": "bigint",
    "int8": "bigint",
    "long": "bigint",
    "varchar": "varchar",
    "text": "varchar",
    "string": "varchar",
    "decimal": "decimal(18,3)",
    "numeric": "decimal(18,3)",
}
_SAME = {
    "abs",
    "ceil",
    "ceiling",
    "floor",
    "exp",
    "ln",
    "sqrt",
    "log",
    "length",
    "lower",
    "upper",
    "trim",
}
_RENAMED = {
    "log10": "log",
    "len": "length",
    "ucase": "upper",
    "lcase": "lower",
    "pow": "power",
    "ifnull": "coalesce",
    "nvl": "coalesce",
    "datediff": "date_diff",
}
_LEVEL = {"+": 1, "-": 1, "*": 2, "/": 2}


class RowValues:
    """Writes row values over one table's columns. Notes what the reader should know in `notes`."""

    def __init__(self, conditions: Conditions, column: Callable[[str], str] = column_text) -> None:
        self.conditions = conditions
        self.column = column
        self.notes: list[str] = []

    def text(self, node: Node) -> str:
        return self._text(node)[0]

    def _text(self, node: Node) -> tuple[str, int]:
        """The text and how tightly it binds: 1 for + and -, 2 for * and /, 3 for the rest."""
        kind = node.kind
        if kind == "col":
            return self.column(node[0]), 3
        if kind in _LITERALS:
            text = literal_text(node)
            return text, 1 if text.startswith("-") else 3
        if kind == "null":
            return "null", 3
        if kind == "neg":
            return f"-{self._within(node[0], 3)}", 1
        if kind == "bin":
            return self._binary(node)
        if kind == "cast":
            return self._cast(node), 3
        if kind == "case":
            text = self.text(node[1])
            for test, value in reversed(node[0]):
                text = f"if({cond_text(self.conditions.true(test))}, {self.text(value)}, {text})"
            return text, 3
        if kind in _TESTS:
            yes, no = cond_text(self.conditions.true(node)), cond_text(self.conditions.false(node))
            return f"if({yes}, true, if({no}, false, null))", 3
        if kind == "call":
            return self._call(node), 3
        raise Untranslatable(f"{describe(node)} in a value")

    def _within(self, node: Node, level: int) -> str:
        text, own = self._text(node)
        return text if own >= level else f"({text})"

    def _binary(self, node: Node) -> tuple[str, int]:
        op, left, right = node.args
        if op == "||":
            return self._concat(node), 3
        if op not in _LEVEL:
            raise Untranslatable(f"the operator {op}")
        if "interval" in (left.kind, right.kind):
            if left.kind == "interval":
                left, right = right, left
                if op == "-":
                    raise Untranslatable("an interval minus a date")
            if left.kind == "interval" or op not in "+-":
                raise Untranslatable("arithmetic on intervals")
            count = right[0] if op == "+" else -right[0]
            return f"date_add('{right[1]}', {count}, {self.text(left)})", 3
        if op == "/" and not never_zero(right):
            self.notes.append(
                "a division inside the SQL has no guard against zero: the engine gives a blank where "
                "the warehouse gives infinity, a blank or an error"
            )
        level = _LEVEL[op]
        if op == "/" and right.kind == "call" and right[0] == "nullif":
            pass  # nullif stays: it is a call of the grammar
        return f"{self._within(left, level)} {op} {self._within(right, level + 1)}", level

    def _concat(self, node: Node) -> str:
        parts: list[Node] = []

        def flatten(part: Node) -> None:
            if part.kind == "bin" and part[0] == "||":
                flatten(part[1])
                flatten(part[2])
            else:
                parts.append(part)

        flatten(node)
        written = f"concat({', '.join(self.text(part) for part in parts)})"
        needed = list(
            dict.fromkeys(itertools.chain.from_iterable(strict_columns(p) for p in parts))
        )
        if not needed:
            return written
        # SQL's || is blank when a part is blank; the engine's concat reads a blank part as no text.
        test = " and ".join(f"{self.column(name)} is not null" for name in needed)
        return f"if({test}, {written}, null)"

    def _cast(self, node: Node) -> str:
        inner, kind = node.args
        value = self.text(inner)
        if kind == "date":
            self.notes.append(
                "a cast to date is written date_trunc('day', ...): the column holds dates or timestamps"
            )
            return f"date_trunc('day', {value})"
        sized = re.fullmatch(r"(?:decimal|numeric)\((\d+)(?:,(\d+))?\)", kind)
        if sized:
            return f"cast({value}, 'decimal({sized[1]},{sized[2] or 0})')"
        if re.fullmatch(r"varchar\(\d+\)", kind):
            kind = "varchar"
        if kind not in _CASTS:
            raise Untranslatable(f"a cast to {kind}")
        return f"cast({value}, '{_CASTS[kind]}')"

    def _call(self, node: Node) -> str:
        name, args = node.args
        name = _RENAMED.get(name, name)
        count = len(args)
        if name in _SAME and count == 1:
            return f"{name}({self.text(args[0])})"
        if name == "round" and (
            count == 1
            or count == 2
            and args[1].kind == "num"
            and re.fullmatch(r"-?\d+", args[1][0])
        ):
            return f"round({', '.join(self.text(a) for a in args)})"
        if (
            name in ("power", "nullif")
            and count == 2
            or name in ("coalesce", "concat")
            and count >= 2
        ):
            if name in ("coalesce", "nullif") and any(a.kind in _TESTS for a in args):
                raise Untranslatable(f"{name}(...) over a condition")
            return f"{name}({', '.join(self.text(a) for a in args)})"
        if name == "replace" and count == 3:
            return f"replace({', '.join(self.text(a) for a in args)})"
        if name in ("substr", "substring") and count in (2, 3) or name == "left" and count == 2:
            args = (args[0], N("num", "1"), args[1]) if name == "left" else args
            if not all(a.kind == "num" and re.fullmatch(r"[1-9]\d*", a[0]) for a in args[1:]):
                raise Untranslatable(
                    f"{name}(...) with a start or length that is not a positive constant"
                )
            return f"substr({', '.join(self.text(a) for a in args)})"
        if name == "date_trunc" and count == 2:
            grain = args[0][0].lower() if args[0].kind == "str" else ""
            if grain not in GRAINS:
                raise Untranslatable(
                    f"date_trunc to {grain or 'an expression'}: the engine's grains are day to year"
                )
            return f"date_trunc('{grain}', {self.text(args[1])})"
        if name == "date_diff" and count == 3 and args[0].kind == "str":
            unit = args[0][0].lower()
            if unit not in ("minute", "hour", *GRAINS):
                raise Untranslatable(f"date_diff in {unit}s")
            return f"date_diff('{unit}', {self.text(args[1])}, {self.text(args[2])})"
        raise Untranslatable(
            f"the function {node[0]}(...) with {count} argument{'' if count == 1 else 's'}"
        )


def never_zero(node: Node) -> bool:
    if node.kind == "num":
        return float(node[0]) != 0
    if node.kind == "call" and node[0] == "nullif" and len(node[1]) == 2:
        return node[1][1].kind == "num" and float(node[1][1][0]) == 0
    return node.kind == "cast" and never_zero(node[0])


_STRICT_CALLS = {
    "abs",
    "ceil",
    "ceiling",
    "floor",
    "exp",
    "ln",
    "sqrt",
    "log",
    "log10",
    "length",
    "len",
    "lower",
    "upper",
    "trim",
    "round",
    "power",
    "pow",
    "replace",
    "substr",
    "substring",
    "left",
    "date_trunc",
    "date_diff",
    "datediff",
}


def strict_columns(node: Node) -> list[str]:
    """The columns whose blank makes the value blank, when nothing else can: the value is blank
    exactly when one of them is."""
    if node.kind == "col":
        return [node[0]]
    if node.kind in _LITERALS:
        return []
    if node.kind == "cast":
        return strict_columns(node[0])
    if node.kind == "neg":
        return strict_columns(node[0])
    if node.kind == "bin" and node[0] in "+-*":
        return strict_columns(node[1]) + strict_columns(node[2])
    if node.kind == "call" and node[0] in _STRICT_CALLS:
        return [name for arg in node[1] for name in strict_columns(arg)]
    if (
        node.kind == "call"
        and node[0] in ("coalesce", "ifnull", "nvl")
        and node[1][-1].kind in _LITERALS
    ):
        return []
    raise Untranslatable(f"|| over {describe(node)}: the converter cannot say when it is blank")


# ---------------------------------------------------- what a test can be when a lookup finds nothing
def outcomes(node: Node, blank: Callable[[Node], bool]) -> frozenset[str]:
    """The truth values (T, F, N) a SQL test can take when every reference `blank` accepts is NULL."""

    def operand_blank(value: Node) -> bool:
        if value.kind == "ref":
            return blank(value)
        if value.kind == "call" and value[0] in _STRICT_CALLS:
            return any(operand_blank(arg) for arg in value[1])
        if value.kind in ("cast", "neg"):
            return operand_blank(value[0])
        if value.kind == "bin":
            return operand_blank(value[1]) or operand_blank(value[2])
        return False

    def touched(value: Node) -> bool:
        return any(part.kind == "ref" and blank(part) for part in walk(value))

    kind = node.kind
    if kind == "not":
        flip = {"T": "F", "F": "T", "N": "N"}
        return frozenset(flip[o] for o in outcomes(node[0], blank))
    if kind in ("and", "or"):
        rank = {"F": 0, "N": 1, "T": 2}
        pick = min if kind == "and" else max
        sets = [outcomes(part, blank) for part in node.args]
        return frozenset(pick(combo, key=lambda o: rank[o]) for combo in itertools.product(*sets))
    if kind == "isnull":
        if operand_blank(node[0]):
            return frozenset("T")
        return frozenset("TF")
    if kind == "distinct":
        left, right = node.args
        if operand_blank(left) or operand_blank(right):
            other = right if operand_blank(left) else left
            return frozenset("T") if other.kind in _LITERALS else frozenset("TF")
        return frozenset("TF")
    if kind in ("cmp", "in", "like", "ilike"):
        sides = node.args[1:] if kind == "cmp" else node.args[:1]
        return frozenset("N") if any(operand_blank(side) for side in sides) else frozenset("TFN")
    if kind == "ref":
        return frozenset("N") if blank(node) else frozenset("TFN")
    return (
        frozenset("TFN") if touched(node) or kind != "bool" else frozenset("T" if node[0] else "F")
    )


# ------------------------------------------------------------------------- the tree as SQL again
def to_sql(node: Node, column: Callable[[str], str]) -> str:
    """The expression as DuckDB SQL, fully bracketed, with `column` naming each column: for the check
    queries the converter hands out, never for the package."""

    def s(part: Node) -> str:
        return to_sql(part, column)

    kind, args = node.kind, node.args
    if kind == "col":
        return column(args[0])
    if kind == "num":
        return f"({args[0]})" if args[0].startswith("-") else args[0]
    if kind == "str":
        return quote_text(args[0])
    if kind in ("null", "bool"):
        return "null" if kind == "null" else str(args[0]).lower()
    if kind == "neg":
        return f"(-{s(args[0])})"
    if kind in ("bin", "cmp"):
        return f"({s(args[1])} {'<>' if args[0] == '!=' else args[0]} {s(args[2])})"
    if kind in ("and", "or"):
        return "(" + f" {kind} ".join(s(part) for part in args) + ")"
    if kind == "not":
        return f"(not {s(args[0])})"
    if kind in ("isnull", "istrue", "isfalse"):
        return f"({s(args[0])} is {kind[2:]})"
    if kind == "distinct":
        return f"({s(args[0])} is distinct from {s(args[1])})"
    if kind == "in":
        return f"({s(args[0])} in ({', '.join(s(item) for item in args[1])}))"
    if kind in ("like", "ilike"):
        return f"({s(args[0])} {kind} {s(args[1])})"
    if kind == "cast":
        return f"cast({s(args[0])} as {args[1]})"
    if kind == "interval":
        return f"interval {args[0]} {args[1]}"
    if kind == "call":
        return f"{args[0]}({', '.join(s(item) for item in args[1])})"
    if kind == "case":
        whens = " ".join(f"when {s(test)} then {s(value)}" for test, value in args[0])
        return f"case {whens} else {s(args[1])} end"
    raise Untranslatable(f"{describe(node)} in a check query")
