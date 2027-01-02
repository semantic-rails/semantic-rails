"""A caller's row condition reads the rows that the same condition reads in the call's `where`.

No expected number is written down. The condition is asked twice, once by the caller's view and
once by the call, and a call that the view refuses shows no row. The readers' key is a derived one;
over two links in a row every key is a stored or a derived one in turn.
"""

import random

import pytest

from semantic_rails import CallerView, RowCondition, query

STORED, DERIVED = "code", "if(code is null, 'none', code)"
CONDITIONS = [
    "age_group != {}",
    "age_group = {}",
    "letter_text != {}",
    "(letter = {} or letter is null)",
]
VALUES = {"age_group": "adult", "letter_text": "yes", "letter": "yes"}
CALLS = {
    "whole": {"metrics": ["loans", "fees"]},
    "by row": {"metrics": ["fees"], "by": ["loan"]},
    "by group": {"metrics": ["loans"], "by": ["reader.age_group"]},
}


@pytest.fixture(scope="module")
def library(duckdb_built, tmp_path_factory):
    draw = random.Random(5)
    readers = [
        (n, f"R-{n}", draw.choice([None, 12, 40]), draw.choice([None, "yes", "no"]))
        for n in range(1, 7)
    ]
    loans = [
        (n, draw.choice([*(f"R-{r}" for r in range(1, 7)), "gone", None]), draw.randrange(1, 100))
        for n in range(24)
    ]
    return duckdb_built(
        tmp_path_factory.mktemp("library"),
        graph="entities: [reader, loan]\nlinks:\n  loan ->? reader: loans\n",
        models={
            "readers": f'table: readers\nderived:\n  reader_key: "{DERIVED}"\n'
            "  age_group: \"if(age >= 18, 'adult', 'child')\"\n"
            "  letter_text: \"coalesce(letter, 'no')\"\n"
            "keys: {reader_key: primary reader}\ndimensions: [letter, age_group, letter_text]\n",
            "loans": "table: loans\nkeys: {loan_no: primary loan, reader: foreign reader}\n"
            "measures: {loans: count(), fees: sum(fee)}\n",
        },
        tables={
            "readers": (
                [("reader_no", "int"), ("code", "text"), ("age", "int?"), ("letter", "text?")],
                readers,
            ),
            "loans": ([("loan_no", "int"), ("reader", "text?"), ("fee", "int")], loans),
        },
    )


def _seen(built, call, condition):
    """The call under a view that holds this condition, and the condition's value."""
    value = next(v for name, v in VALUES.items() if name in condition)
    view = CallerView(
        row_conditions={"reader": RowCondition(where=condition.format(":v"), params={"v": value})}
    )
    return query(built.package, call, connection=built.connection, caller_view=view), value


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("condition", CONDITIONS)
def test_a_row_condition_reads_the_rows_of_the_same_where(library, condition, name):
    seen, value = _seen(library, CALLS[name], condition)
    if name == "whole":
        assert seen.rows is None  # refused, and so no row is shown
        return
    column = condition.replace("(", "").split()[0]
    where = condition.format(f"'{value}'").replace(column, f"reader.{column}")
    own = query(library.package, {**CALLS[name], "where": [where]}, connection=library.connection)
    assert own.rows is not None, f"not answered: {own.message}"
    assert seen.rows == own.rows


def test_a_call_that_is_not_answered_says_what_would_answer_it(library):
    """With a stored key every such call is answered (`all stored` below), so the refusal names it."""
    seen, _ = _seen(library, CALLS["whole"], CONDITIONS[0])
    assert seen.rows is None
    assert "link these tables by a stored column" in seen.not_permitted.fix


# ------------------------------------------------------------------ two links in a row
TO_A_MEMBER = "if(reader is null, 'R-1', reader)"  # a gold adult, whom every condition may name
CHAINS = {  # the loans' key, the readers' key, and the loans' own link to a reader
    "all stored": (STORED, STORED, "reader"),
    "loan derived": (DERIVED, STORED, "reader"),
    "reader derived": (STORED, DERIVED, "reader"),
    "link derived": (STORED, STORED, TO_A_MEMBER),
    "all derived": (DERIVED, DERIVED, TO_A_MEMBER),
}
CHAIN_VALUES = {
    "level = {}": "gold",
    "group_name != {}": "adult",
    "level in ({})": ["gold", "tin"],
    "level not in ({})": ["gold", "tin"],
    "(level = {} or level is null)": "gold",
}
CHAIN_CALLS = {
    "whole": {"metrics": ["fines", "owed"]},
    "by row": {"metrics": ["owed"], "by": ["fine"]},
    "by the middle": {"metrics": ["owed"], "by": ["loan.shelf"]},
    "by the far end": {"metrics": ["owed"], "by": ["loan.reader.group_name"]},
}
CELLS = [  # each condition and each call at least once
    ("whole", "level = {}"),
    ("by row", "group_name != {}"),
    ("by row", "level in ({})"),
    ("by the middle", "level not in ({})"),
    ("by the far end", "level in ({})"),
    ("whole", "(level = {} or level is null)"),
]
REFUSED = {  # the calls that a view with a condition on the readers is refused, whatever it says
    "all stored": set(),
    "loan derived": {"whole", "by the middle"},
    "reader derived": set(CHAIN_CALLS),
    "link derived": set(),
    "all derived": set(CHAIN_CALLS),
}


def _keyed(table, entity, text, derived, rest):
    key = "code" if text == STORED else "own_key"
    lines = ([] if text == STORED else [f'own_key: "{text}"']) + derived
    written = "derived:\n" + "".join(f"  {line}\n" for line in lines) if lines else ""
    return f"table: {table}\n{written}keys: {{{key}: primary {entity}{rest[0]}}}\n{rest[1]}"


@pytest.fixture(scope="module", params=list(CHAINS))
def chain(request, duckdb_built, tmp_path_factory):
    """Fines of loans, and loans of readers. Some name no loan or no reader, and one loan and one
    reader have no code."""
    draw = random.Random(9)
    loan, reader, link = CHAINS[request.param]
    linked = "reader" if link == "reader" else "own_link"
    codes = [*(f"R-{n}" for n in range(1, 7)), None]
    readers = [
        (code, draw.choice([None, 12, 40]), draw.choice([None, "gold", "tin"]))
        for code in codes[1:]
    ]
    readers.append(("R-1", 40, "gold"))
    loans = [
        (code, draw.choice([*codes, "gone"]), draw.choice(["a", "b"]))
        for code in [*(f"L-{n}" for n in range(1, 13)), None]
    ]
    fines = [
        (n, draw.choice([*(code for code, *_ in loans), "gone"]), draw.randrange(1, 100))
        for n in range(40)
    ]
    texts = {name: (name, "text?") for name in ("code", "reader", "shelf", "level", "loan")}
    built = duckdb_built(
        tmp_path_factory.mktemp("chain"),
        graph="entities: [reader, loan, fine]\n"
        "links:\n  fine ->? loan: fines\n  loan ->? reader: loans\n",
        models={
            "readers": _keyed(
                "readers",
                "reader",
                reader,
                ["group_name: \"if(age >= 18, 'adult', 'child')\""],
                ("", "dimensions: [level, group_name]\n"),
            ),
            "loans": _keyed(
                "loans",
                "loan",
                loan,
                [] if link == "reader" else [f'own_link: "{link}"'],
                (f", {linked}: foreign reader", "dimensions: [shelf]\n"),
            ),
            "fines": "table: fines\nkeys: {fine_no: primary fine, loan: foreign loan}\n"
            "measures: {fines: count(), owed: sum(fee)}\n",
        },
        tables={
            "readers": ([texts["code"], ("age", "int?"), texts["level"]], readers),
            "loans": ([texts["code"], texts["reader"], texts["shelf"]], loans),
            "fines": ([("fine_no", "int"), texts["loan"], ("fee", "int")], fines),
        },
    )
    return request.param, built


def test_a_row_condition_two_links_away_reads_the_rows_of_the_same_where(chain, print_at_the_end):
    keys, built = chain
    refused, other = set(), []
    for name, condition in CELLS:
        call, value = CHAIN_CALLS[name], CHAIN_VALUES[condition]
        rule = RowCondition(where=condition.format(":v"), params={"v": value})
        view = CallerView(row_conditions={"reader": rule})
        seen = query(built.package, call, connection=built.connection, caller_view=view)
        if seen.rows is None:
            assert seen.reason == "not_permitted", f"not answered: {seen.message}"
            refused.add((name, condition))
            continue
        column = condition.replace("(", "").split()[0]
        texts = ", ".join(f"'{text}'" for text in ([value] if isinstance(value, str) else value))
        where = condition.format(texts).replace(column, f"loan.reader.{column}")
        own = query(built.package, {**call, "where": [where]}, connection=built.connection)
        assert own.rows is not None, f"not answered: {own.message}"
        other += [(name, condition)] if seen.rows != own.rows else []
    answered = len(CELLS) - len(refused)
    print_at_the_end(f"{keys}: {answered} answered, {len(refused)} refused, {len(other)} differ")
    assert other == []
    assert refused == {cell for cell in CELLS if cell[0] in REFUSED[keys]}
