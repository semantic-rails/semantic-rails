"""The public API: the names it exports and the signatures of its functions.

Rules held:
- `SqlExecutor` is a `typing.Protocol` whose one method is `execute(sql, params=())`, and it
  declares nothing else: `supports_parameters` is no member of it. Its `supports_parameters` is
  optional and "read as false when absent", so it is no member of the Protocol.
- `catalog`, `render_text` and `load_package` take no connection; `connection` is a keyword of
  `query`, `export`, `values`, `check_package`, `profile` and `export_contract`.
- `query_tag` belongs to `query()`.
- `caller_view` is taken by `catalog`, `values` `query` and `export` only.
- `render_text` of the API is the function, re-exported.
- Every public type is a Pydantic model with extra="forbid" and frozen=True; the call is also
  strict."""

from __future__ import annotations

import inspect

import pytest

import semantic_rails
from semantic_rails.call import Call, CallTime

FUNCTIONS = [
    "load_package",
    "check_package",
    "catalog",
    "values",
    "query",
    "export",
    "render_text",
    "export_contract",
    "profile",
]
TYPES = [
    "Package",
    "PackageInvalid",
    "Finding",
    "CheckReport",
    "CheckItem",
    "Catalog",
    "Values",
    "Profile",
    "QueryResult",
    "ExportReport",
    "CallerView",
    "RowCondition",
]
FROZEN_LIST = FUNCTIONS + ["__version__"] + TYPES

POK = inspect.Parameter.POSITIONAL_OR_KEYWORD
KW = inspect.Parameter.KEYWORD_ONLY
NO = inspect.Parameter.empty

SIGNATURES = {
    "load_package": [("path", POK, NO)],
    "check_package": [
        ("package", POK, NO),
        ("live", KW, True),
        ("only", KW, None),
        ("models", KW, None),
        ("full", KW, False),
        ("counts_only", KW, False),
        ("timeout_s", KW, 30.0),
        ("max_rows", KW, 1_000_000),
        ("connection", KW, None),
        ("against", KW, None),
        ("calls", KW, None),
        ("snapshot_id", KW, None),
        ("suggest_links", KW, False),
        ("source_column", KW, None),
        ("cache_dir", KW, None),
        ("recheck", KW, False),
    ],
    "catalog": [
        ("package", POK, NO),
        ("search", KW, None),
        ("kind", KW, None),
        ("name", KW, None),
        ("tag", KW, None),
        ("caller_view", KW, None),
        ("tables_read", KW, False),
    ],
    "values": [
        ("package", POK, NO),
        ("name", POK, NO),
        ("search", KW, None),
        ("limit", KW, 50),
        ("offset", KW, 0),
        ("caller_view", KW, None),
        ("connection", KW, None),
    ],
    "query": [
        ("package", POK, NO),
        ("call", POK, NO),
        ("caller_view", KW, None),
        ("dry_run", KW, False),
        ("connection", KW, None),
        ("timeout_s", KW, None),
        ("query_tag", KW, None),
    ],
    "export": [
        ("package", POK, NO),
        ("call", POK, NO),
        ("to", POK, NO),
        ("format", KW, None),
        ("caller_view", KW, None),
        ("connection", KW, None),
        ("timeout_s", KW, None),
        ("max_rows", KW, None),
        ("row_chunk_size", KW, 10_000),
    ],
    # render_text(result, *, include: Collection[Literal[...]] = (), verbose: bool = False)
    "render_text": [("result", POK, NO), ("include", KW, ()), ("verbose", KW, False)],
    "export_contract": [
        ("package", POK, NO),
        ("format", KW, "contract"),
        ("physical_types", KW, True),
        ("connection", KW, None),
    ],
    "profile": [
        ("package", POK, NO),
        ("table", POK, None),
        ("full", KW, False),
        ("counts_only", KW, False),
        ("timeout_s", KW, 30.0),
        ("max_rows", KW, 1_000_000),
        ("connection", KW, None),
    ],
}


def _params(name: str) -> list[tuple[str, object, object]]:
    fn = getattr(semantic_rails, name)
    return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values()]


# ----------------------------------------------------------------
def test_all_holds_exactly_the_frozen_list_argument_invalid_and_sql_executor():
    # ArgumentInvalid is in __all__; SqlExecutor is "a typing.Protocol on the import list", so
    # __all__ has 24 names
    assert set(semantic_rails.__all__) == set(FROZEN_LIST) | {"ArgumentInvalid", "SqlExecutor"}
    assert len(semantic_rails.__all__) == len(set(semantic_rails.__all__)) == 24


# ---------------------------------------------------------------- SqlExecutor
def test_sql_executor_is_a_protocol_importable_from_the_top_level_package():
    # "The public name of that shape is `SqlExecutor`, a `typing.Protocol` on the import list"
    import typing

    from semantic_rails import SqlExecutor

    assert typing.Protocol in SqlExecutor.__mro__
    with pytest.raises(TypeError):
        SqlExecutor()  # a Protocol is a shape: it cannot be built


def test_sql_executor_asks_for_one_method_execute_with_sql_and_params_defaulting_to_empty():
    # "a method `execute(sql: str, params: Sequence[Any] = ()) -> Sequence[Mapping[str, Any]]`"
    from semantic_rails import SqlExecutor

    assert [n for n, v in vars(SqlExecutor).items() if not n.startswith("_") and callable(v)] == [
        "execute"
    ]
    params = list(inspect.signature(SqlExecutor.execute).parameters.values())
    assert [p.name for p in params][1:] == ["sql", "params"]
    assert (params[1].default, params[2].default) == (NO, ())
    assert all(p.kind is POK for p in params)


def test_supports_parameters_is_no_member_of_the_protocol():
    from semantic_rails import SqlExecutor

    assert not hasattr(SqlExecutor, "supports_parameters")
    assert "supports_parameters" not in getattr(SqlExecutor, "__annotations__", {})


def test_argument_invalid_is_importable_from_the_top_level_package():
    from semantic_rails.findings import ArgumentInvalid

    assert semantic_rails.ArgumentInvalid is ArgumentInvalid


@pytest.mark.parametrize("name", FROZEN_LIST)
def test_every_frozen_name_is_importable_from_the_top_level_package(name):
    assert hasattr(semantic_rails, name)


def test_version_is_a_string():
    assert isinstance(semantic_rails.__version__, str) and semantic_rails.__version__


@pytest.mark.parametrize("name", FUNCTIONS)
def test_each_public_function_is_defined_in_api_or_is_render_text(name):
    import semantic_rails.api as api

    if name == "render_text":
        from semantic_rails._render_text import render_text

        assert semantic_rails.render_text is render_text
        assert callable(semantic_rails.render_text)
    else:
        assert getattr(semantic_rails, name) is getattr(api, name)


# ---------------------------------------------------------------- signatures
@pytest.mark.parametrize("name", FUNCTIONS)
def test_signature_has_the_parameters_kinds_and_defaults_of_the_reference(name):
    got = _params(name)
    want = SIGNATURES[name]
    assert [(n, k) for n, k, _ in got] == [(n, k) for n, k, _ in want]
    for (n, _, d_got), (_, _, d_want) in zip(got, want, strict=False):
        if d_want is NO:
            assert d_got is NO, n
        else:
            assert d_got == d_want and type(d_got) is type(d_want), (n, d_got, d_want)


@pytest.mark.parametrize("name", ["catalog", "render_text", "load_package"])
def test_functions_that_never_talk_to_a_warehouse_take_no_connection(name):
    assert "connection" not in [n for n, _, _ in _params(name)]


@pytest.mark.parametrize(
    "name", ["query", "export", "values", "check_package", "profile", "export_contract"]
)
def test_functions_that_talk_to_a_warehouse_take_connection_as_a_keyword_defaulting_to_none(name):
    params = {n: (k, d) for n, k, d in _params(name)}
    assert params["connection"] == (KW, None)


@pytest.mark.parametrize(
    "name", ["values", "export_contract", "catalog", "load_package", "render_text"]
)
def test_only_query_takes_query_tag(name):
    assert "query_tag" not in [n for n, _, _ in _params(name)]


@pytest.mark.parametrize("name", ["values", "export_contract"])
def test_values_and_export_contract_take_no_timeout(name):
    assert "timeout_s" not in [n for n, _, _ in _params(name)]


@pytest.mark.parametrize("name", ["check_package", "profile", "export_contract", "load_package"])
def test_author_tools_take_no_caller_view(name):
    assert "caller_view" not in [n for n, _, _ in _params(name)]


# ---------------------------------------------------------------- the public types
@pytest.mark.parametrize("name", [t for t in TYPES if t != "PackageInvalid"])
def test_every_public_model_forbids_unknown_keys_and_is_frozen(name):
    model = getattr(semantic_rails, name)
    assert model.model_config.get("extra") == "forbid"
    assert model.model_config.get("frozen") is True


@pytest.mark.parametrize("model", [Call, CallTime])
def test_the_call_models_are_strict_frozen_and_forbid_unknown_keys(model):
    assert model.model_config.get("strict") is True
    assert model.model_config.get("extra") == "forbid"
    assert model.model_config.get("frozen") is True


def test_package_invalid_is_an_exception_and_not_a_model():
    assert issubclass(semantic_rails.PackageInvalid, Exception)
    assert not hasattr(semantic_rails.PackageInvalid, "model_fields")
