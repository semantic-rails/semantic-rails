"""What a refusal offers a caller whose view hides a date.

Rule held:
- A call by a date one of its measures is never dated by offers each measure on its own where the
  others have a date to choose. A measure with one date the caller may use has none to choose, so
  it is not offered: the offer would say that another measure of the call has a date the caller may
  not see. It is the same with either value of `hidden_as`.
"""

from __future__ import annotations

from semantic_rails import CallerView, query
from semantic_rails.loader import load_package_texts

FILES = {
    "package.yml": "package: shop\ntimezone: UTC\nwarehouse: duckdb\nschema: main\n",
    "graph.yml": "entities: [customer]\n",
    "models/orders.yml": "table: orders\nclocks: [ordered_at, paid_at]\n"
    "measures:\n  orders: count()\n  paid_orders: count() by paid_at\n",
}
CALL = {"metrics": ["orders", "paid_orders"], "time": {"grain": "month", "clock": "ordered_at"}}


def test_a_measure_with_one_date_left_is_not_offered_on_its_own():
    loaded = load_package_texts(FILES, root="shop")
    assert loaded.package is not None, loaded.findings

    def offered(view: CallerView | None) -> list[str]:
        reply = query(loaded.package, CALL, caller_view=view, dry_run=True)
        assert reply.reason == "forbidden_by_rule", reply.message
        return [offer.means for offer in reply.instead]

    assert offered(None) == [
        "ask paid_orders on its own, dated by paid_at",
        "ask orders on its own, dated by ordered_at",
    ]
    for hidden_as in ("not_permitted", "not_defined"):
        view = CallerView(hidden_names=frozenset({"paid_at"}), hidden_as=hidden_as)
        assert offered(view) == []
