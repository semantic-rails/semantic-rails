"""semantic_rails.grammar: the one-line grammar, and governed runtime aggregation on its trees.

Implements the package grammar, every form; governed runtime aggregation, its rules and the
non-additive grouping rule; and the spellings the compiler lowers. Its boundary is `parse`,
`print_tree`, `classify_measure`, `names_in`, `check_formula`, the parsed tree, `Governance` and
`MeasureFacts`.

The parser is written with pyparsing. The grammar is small and closed.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from decimal import Decimal
from typing import Any, Literal, NoReturn, cast

import pyparsing as pp

from semantic_rails.refusal import Instead, Refusal
from semantic_rails.shapes import Grain, MeasureClass

# ruff: noqa: F401 -- This module retains the original grammar imports.
from ._grammar.atoms import (
    _COMMA,
    _CONDITION,
    _LITERAL,
    _LP,
    _ROW_CONDITION,
    _RP,
    _arithmetic,
    _build_atom,
    _conditions,
    _dated_literal,
    _fold_arithmetic,
    _fold_logic,
    _kw,
    _like_fix,
    _name,
    _named,
    _not_reserved,
    _parameter,
    _period_literal,
    _period_value,
    _quoted,
    _reference,
    _signed_number,
    _skw,
    _Tail,
    _text,
    _text_value,
    _unsigned_number,
    _Word,
)
from ._grammar.checks import (
    _DISTINCT_GOVERNANCE,
    _ON_ITS_OWN,
    _article,
    _Checker,
    _children,
    _classes_of,
    _composed,
    _composed_name,
    _direct_names,
    _divides,
    _FormulaChecks,
    _has_quotient,
    _one_step,
    _rebuilt,
    _Refused,
    _replace,
    _special,
    _time_depth,
    _unsummable,
    check_formula,
)
from ._grammar.classification import (
    _ACROSS,
    _FORMS,
    _TABLE,
    _TIMED_FORMS,
    _WHY,
    _class_allows,
    classify_measure,
)
from ._grammar.forms import (
    _OLD_FOR_ENTRIES,
    _PARSERS,
    _arrowed,
    _build_for,
    _for_entry,
    _for_parts,
    _key_columns,
    _key_line,
    _old_for_entries,
    _order_entry,
    _parser,
    _route_value,
)
from ._grammar.formulas import (
    _CALL_FORMULA,
    _METRIC_FORMULA,
    _count_of,
    _formula,
    _per_target,
    _unit_of,
    _unit_rank,
)
from ._grammar.literals import (
    _LONGEST_WHOLE,
    _check_name,
    _fail,
    _function_list,
    _month_end,
    _number,
    _period,
    _show_number,
)
from ._grammar.names import names_in
from ._grammar.parser import (
    _NOT_ADDITIVE,
    _SHORT_TEXT,
    _SQL_WORDS,
    _TIME_WORD_FIX,
    _TIME_WORDS,
    _check_warehouse,
    _depth,
    _diagnose,
    _parse_long,
    _parse_once,
    _rewritten_for_entry,
    parse,
)
from ._grammar.printer import (
    _PRECEDENCE,
    _is_formula,
    _print_arithmetic,
    _print_condition,
    _print_formula,
    _print_measure_line,
    _print_operand,
    _print_reference,
    _print_row,
    _print_value,
    _quote_step,
    _units,
    print_tree,
)
from ._grammar.rows import (
    _ROW,
    _bad_call,
    _build_call,
    _call_fallback,
    _cast_type,
    _measure_line,
    _quoted_word,
    _row_arg,
    _row_value,
    _unit,
    _whole,
)
from ._grammar.trees import (
    And,
    Arithmetic,
    CallNode,
    ChainStep,
    CmpOp,
    Comparison,
    Condition,
    Conversion,
    DistinctCount,
    ForEntry,
    Form,
    Formula,
    Governance,
    GrammarError,
    If,
    InList,
    IsNull,
    KeySpec,
    LinkKey,
    Lit,
    MeasureFacts,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Not,
    Or,
    OrderEntry,
    Parameter,
    Period,
    Reference,
    RouteKey,
    RouteValue,
    RowValue,
    Share,
    Statistic,
    TextMatch,
    TimeFunction,
    Tree,
    _tree_depth,
    _walk,
)
from ._grammar.words import (
    _CAST_TYPES,
    _COLUMN_RULE,
    _CONVERSION_UNITS,
    _CURRENCIES,
    _DIFF_UNITS,
    _DIFF_UNITS_DROPPED,
    _FORM_SHAPES,
    _FORMULA_FORMS,
    _GRAIN_RANK,
    _IDENT,
    _MAX_DEPTH,
    _MAX_TREE_DEPTH,
    _MEASURE_FORMS,
    _NAME_RULE,
    _NO_CALLS,
    _NO_DECIMAL_CAST,
    _ONE_ARG,
    _POINT_STATS,
    _ROW_CALL_FORMS,
    _STATS,
    _SUMMING,
    _TIME_FUNCTIONS,
    _TIME_UNITS,
    _UNSTABLE_CASE_LETTERS,
    _UNSTABLE_CASE_RANGES,
    FORMULA_FUNCTIONS,
    GRAINS,
    MEASURE_FUNCTIONS,
    RESERVED,
    ROW_CALLS,
    UNITS,
)
