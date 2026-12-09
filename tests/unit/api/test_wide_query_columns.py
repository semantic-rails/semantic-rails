"""Column types and count values of wide results and repeated formulas."""

from decimal import Decimal

from semantic_rails import query
from semantic_rails._answer import _Shape
from semantic_rails.loader import load_package_texts


class PageRows:
    """The page returns the supplied rows. The other statements return no rows."""

    def __init__(self, *rows):
        self.rows = list(rows)

    def execute(self, sql, params=()):
        rows, self.rows = self.rows, []
        return rows


def test_formula_lookup_work_grows_with_the_number_of_output_columns(pigeon_texts, monkeypatch):
    expansions = 0
    expand = _Shape._expanded

    def counted(shape, formula):
        nonlocal expansions
        expansions += 1
        return expand(shape, formula)

    monkeypatch.setattr(_Shape, "_expanded", counted)
    work = []
    for width in (8, 32):
        names = [f"value_{i}" for i in range(width)]
        files = dict(pigeon_texts)
        files["models/email_sends.yml"] += "".join(
            f"  {name}: sum(amount_{i})\n" for i, name in enumerate(names)
        )
        package = load_package_texts(files).package
        assert package is not None
        expansions = 0
        result = query(package, {"metrics": names}, connection=PageRows())
        assert result.verdict == "defined" and result.rows == []
        assert [(c.name, c.type) for c in result.columns] == [(n, None) for n in names]
        work.append(expansions)

    assert 0 < work[1] <= 4 * work[0]


def test_blank_alias_uses_first_typed_formula_and_count_alias_keeps_whole_numbers(pkg):
    metrics = [
        {"blank": "sms_cost"},
        {"first_cost": "sms_cost"},
        {"next_cost": "sms_cost"},
        {"negative_cost": "-sms_cost"},
        {"send_count": "sms_sent"},
    ]
    result = query(
        pkg,
        {"metrics": metrics},
        connection=PageRows(
            {
                "blank": None,
                "first_cost": Decimal("2.50"),
                "next_cost": 3.0,
                "negative_cost": None,
                "send_count": Decimal("2"),
            }
        ),
    )
    assert result.verdict == "composed"
    assert [column.type for column in result.columns] == [
        "decimal",
        "decimal",
        "float",
        "decimal",
        "decimal",
    ]
    assert result.rows == [[None, "2.50", 3.0, None, 2]]
