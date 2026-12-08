"""sql.

Packages used, every one held in memory:
- Pigeon with `week_start: sunday`.
- Pigeon with `fill.empty_periods: zero` (the package default the call overrides).
- Pigeon with `fill.snapshot_gaps: carry_forward`.
- Pigeon with the user-to-account link held by a dated mapping table: attributes that change over
  time.
- Pigeon with a conversion (`conversion(base, converted per <entity>, within <n> <unit>)`, each
  operand an event count on a table with a `primary` key line): sign-ups and purchases of a user,
  `purchase_rate: conversion(signups, purchases per user, within 7 days)`. Pigeon has no event pair,
  so the two tables are added; the converted table alone lists `source`.
- Pigeon on PostgreSQL with the accounts table written with capitals, `table: Accounts`.

No expected number is set here. `NOW` is a moment after Pigeon's last row ("with a `now` after that
day")."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView
from semantic_rails.compiler import build_statements
from semantic_rails.loader import load_package_texts
from semantic_rails.refusal import Refusal
from semantic_rails.routing import route_call
from semantic_rails.seam import bind_view
from semantic_rails.sql_ast import StatementSet

NOW = dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.UTC)

WAREHOUSES = (
    "duckdb",
    "snowflake",
    "postgres",
    "bigquery",
    "databricks",
    "motherduck",
    "ducklake",
    "athena",
    "clickhouse",
)

# package.yml and graph.yml are the smallest the format takes (warehouse and schema are required).
TRACK_TEXTS = {
    "package.yml": "package: track\nwarehouse: duckdb\nschema: analytics\n",
    "graph.yml": "entities: [track, slot]\n",
    "models/matches.yml": (
        "table: analytics.fct_track_matches\n"
        "derived:\n"
        "  slot_key: if(slot_id starts_with 'SLOT-', substr(slot_id, 6), slot_id)\n"
        "keys:\n"
        "  track_id: foreign track\n"
        "  slot_key: foreign slot\n"
        "clocks: [processed_at]\n"
        "measures:\n"
        "  matches: count()\n"
    ),
    "models/slots.yml": (
        "table: analytics.slots_mart\nkeys:\n  slot_id: primary slot\ndimensions: [country_code]\n"
    ),
}

DATED_MAPPING = (
    "table: user_accounts\n"
    "keys:\n"
    "  user_id: unique user\n"
    "  account_id: foreign account\n"
    "valid: [valid_from, valid_to]\n"
)


CONVERSION_MODELS = {
    "models/signups.yml": (
        "table: signups\nkeys:\n  signup_id: primary signup\n  user_id: foreign user\n"
        "clocks: [signed_up_at]\nmeasures:\n  signups: count()\n"
    ),
    "models/purchases.yml": (
        "table: purchases\nkeys:\n  purchase_id: primary purchase\n  user_id: foreign user\n"
        "clocks: [purchased_at]\ndimensions: [source]\nmeasures:\n  purchases: count()\n"
    ),
    "metrics/conversion.yml": "purchase_rate: conversion(signups, purchases per user, within 7 days)\n",
}


def _replace(texts: dict[str, str], path: str, old: str, new: str) -> None:
    assert old in texts[path], f"{path} no longer holds {old!r}"
    texts[path] = texts[path].replace(old, new, 1)


def variant_texts(pigeon: dict[str, str], variant: str, warehouse: str) -> dict[str, str]:
    if variant == "track":
        texts = dict(TRACK_TEXTS)
        _replace(texts, "package.yml", "warehouse: duckdb", f"warehouse: {warehouse}")
        return texts
    texts = dict(pigeon)
    _replace(texts, "package.yml", "warehouse: duckdb", f"warehouse: {warehouse}")
    if variant == "pigeon":
        pass
    elif variant == "week_sunday":
        _replace(texts, "package.yml", "week_start: monday", "week_start: sunday")
    elif variant == "fill_zero":
        _replace(texts, "package.yml", "empty_periods: none", "empty_periods: zero")
    elif variant == "carry_forward":
        _replace(texts, "package.yml", "snapshot_gaps: none", "snapshot_gaps: carry_forward")
    elif variant == "dated":
        _replace(texts, "models/users.yml", "  account_id: foreign account\n", "")
        _replace(texts, "graph.yml", "user -> account: users", "user -> account: user_accounts")
        texts["models/user_accounts.yml"] = DATED_MAPPING
    elif variant == "conversion":
        _replace(
            texts,
            "graph.yml",
            "entities: [account, user, campaign]",
            "entities: [account, user, campaign, signup, purchase]",
        )
        texts.update(CONVERSION_MODELS)
    elif variant == "capital_table":
        _replace(texts, "models/accounts.yml", "table: accounts", "table: Accounts")
    elif variant == "cohort":
        _replace(
            texts,
            "models/users.yml",
            "keys:\n",
            "derived:\n  signup_month: date_trunc('month', created_at)\nkeys:\n",
        )
        _replace(
            texts,
            "models/users.yml",
            "dimensions: [country, role]",
            "dimensions: [country, role, signup_month]",
        )
    elif variant == "cast_keys":
        _replace(
            texts,
            "models/sms_sends.yml",
            "keys:\n",
            "derived:\n  segments_text: cast(segments, 'varchar')\n"
            "  segments_number: cast(segments, 'bigint')\nkeys:\n",
        )
        _replace(
            texts,
            "models/sms_sends.yml",
            "dimensions: [segments]",
            "dimensions: [segments, segments_text, segments_number]",
        )
    else:
        raise AssertionError(f"unknown variant {variant}")
    return texts


def _view_key(view: CallerView | None) -> str | None:
    """A cache key for a view. Its JSON dump alone would not do: a uuid.UUID and a str of the same text
    dump alike and bind differently, so the type of every value is part of the key."""
    if view is None:
        return None
    kinds = sorted(
        (
            entity,
            name,
            [type(item).__name__ for item in value]
            if isinstance(value, list)
            else type(value).__name__,
        )
        for entity, condition in view.row_conditions.items()
        for name, value in condition.params.items()
    )
    return json.dumps(view.model_dump(mode="json"), sort_keys=True, default=str) + repr(kinds)


class SqlEnv:
    """Builds the boundary's inputs from earlier boundaries' entry functions, and caches them."""

    def __init__(self, pigeon_texts: dict[str, str]):
        self._pigeon = pigeon_texts
        self._packages: dict = {}
        self._built: dict = {}

    def package(self, variant: str = "pigeon", warehouse: str = "duckdb"):
        key = (variant, warehouse)
        if key not in self._packages:
            result = load_package_texts(
                variant_texts(self._pigeon, variant, warehouse), root=variant
            )
            assert result.loaded is not None, [(f.code, f.file, f.line) for f in result.findings]
            self._packages[key] = result.loaded
        return self._packages[key]

    def route(self, call: dict, variant: str = "pigeon", warehouse: str = "duckdb"):
        routed = route_call(self.package(variant, warehouse), parse_call(Call.model_validate(call)))
        assert not isinstance(routed, Refusal), (routed.verdict, routed.reason, routed.subject)
        return routed

    def bound(
        self, call: dict, view: CallerView, variant: str = "pigeon", warehouse: str = "duckdb"
    ):
        return bind_view(
            self.package(variant, warehouse), self.route(call, variant, warehouse), view
        )

    def build_raw(
        self,
        call: dict,
        variant: str = "pigeon",
        warehouse: str = "duckdb",
        view: CallerView | None = None,
    ):
        key = (json.dumps(call, sort_keys=True), variant, warehouse, _view_key(view))
        if key not in self._built:
            package = self.package(variant, warehouse)
            routed = self.route(call, variant, warehouse)
            bound = None if view is None else bind_view(package, routed, view)
            self._built[key] = build_statements(package, routed, now=NOW, view=bound)
        return self._built[key]

    def build(
        self,
        call: dict,
        variant: str = "pigeon",
        warehouse: str = "duckdb",
        view: CallerView | None = None,
    ) -> StatementSet:
        built = self.build_raw(call, variant, warehouse, view)
        assert isinstance(built, StatementSet), (
            getattr(built, "verdict", None),
            getattr(built, "reason", None),
            getattr(built, "subject", None),
        )
        return built


@pytest.fixture(scope="session")
def sql_env(_pigeon_texts_once) -> SqlEnv:
    return SqlEnv(dict(_pigeon_texts_once))
