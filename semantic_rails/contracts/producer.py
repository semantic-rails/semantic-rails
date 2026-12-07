"""The v1 validation contract of a 0.4.0 package: the package's lineage and the contract's rows.

The contract repos' door, ``semantic_rails.contracts.export_semantic_contract``, is the JSON dump
of ``semantic_rails.export_contract``, which builds its rows here. The new engine's modules are
imported inside these functions, so importing ``semantic_rails.contracts`` loads none of them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from semantic_rails import __version__
from semantic_rails.sql_identifiers import relation_parts

if TYPE_CHECKING:
    from semantic_rails.contracts.model import Contract
    from semantic_rails.package_model import LoadedPackage, Package

CONTRACT_FORMAT_VERSION = 1


def export_semantic_contract(
    path: str | Path | Package, *, physical_types: bool = True
) -> dict[str, Any]:
    """The v1 validation contract of a 0.4.0 package, as the plain dict the contract repos read.

    It is the JSON dump of ``semantic_rails.export_contract(path)``: a path that does not load
    raises ``PackageInvalid``, as ``load_package`` does, and
    ``physical_types`` is passed on unchanged.
    """
    from semantic_rails.api import export_contract

    contract = cast("Contract", export_contract(path, physical_types=physical_types))
    return contract.model_dump(mode="json")


def semantic_hash(package: LoadedPackage) -> str:
    """The package's ``semantic_hash``, as the v1 contract and the metric document both carry it:
    ``"sha256:"`` and the loaded package's digest."""
    return f"sha256:{package.sha256}"


# The catalog of the export's connection, read for types and existence: for each
# table found, its columns as the warehouse spells them, each with its type.
ColumnCatalog = Mapping[str, Mapping[str, str]]


def package_lineage(package: LoadedPackage) -> dict[str, frozenset[str]]:
    """The package's lineage: the union of ``physical_lineage`` over one statement per definition
    and per way, with no warehouse and no caller. Tables come in name order."""
    from semantic_rails.contracts._walk import walk_package
    from semantic_rails.lineage import physical_lineage

    reads: dict[str, set[str]] = {}
    for walked in walk_package(package):
        for table, columns in physical_lineage(walked.tree).items():
            reads.setdefault(table, set()).update(columns)
    return {table: frozenset(reads[table]) for table in sorted(reads)}


def package_contract(package: LoadedPackage, catalog: ColumnCatalog | None) -> Contract:
    """The v1 contract of a loaded package: the package's lineage written into the v1 shape.

    One row per model, its id the model's name and its relation the table the SQL reads.
    A row lists every column the walk reads from its table and every column the package files
    name for the model; a derived name is never listed, the real columns its expression names
    are. A column the walk reads from a table two models share goes to the models that name
    it, or to both when neither does. ``required_by`` names each definition that names the column
    or that the walk reads it for, ``<kind>:<name>``, each once, except that a key or
    attribute read from a table that holds no measure and no link, along any way but the table's
    own key of the entity, names none (a call starts only on a measure's table and passes through
    a table with no measure only when it links two entities), though the column is still listed.
    With a ``catalog`` (the export's connection), a table found there loses every column it does
    not have and each column is listed once, as the package spells it, with the catalog's type; a
    table not found there, or no catalog at all, keeps its columns unchecked and untyped, and lists
    once the names that differ only in letter case.
    """
    from semantic_rails.contracts._walk import named_columns, table_of, walk_package
    from semantic_rails.contracts.model import (
        Contract,
        Producer,
        SemanticColumn,
        SemanticContract,
        SemanticPackage,
        SemanticResource,
    )
    from semantic_rails.lineage import physical_lineage

    read: dict[str, dict[str, set[str]]] = {}
    for walked in walk_package(package):
        for table, columns in physical_lineage(walked.tree).items():
            for column in columns:
                labels = read.setdefault(table, {}).setdefault(column, set())
                if walked.credited:
                    labels.add(walked.definition)
    named = named_columns(package)
    owners: dict[str, list[str]] = {}
    for model in package.models:
        owners.setdefault(table_of(package, model), []).append(model)

    rows: dict[str, tuple[str, dict[str, set[str]]]] = {}
    for model in package.models:
        table = table_of(package, model)
        own = {column: set(labels) for column, labels in named.get(model, {}).items()}
        sharing = owners[table]
        for column, labels in read.get(table, {}).items():
            named_by = [other for other in sharing if column in named.get(other, {})]
            if len(sharing) == 1 or model in named_by or not named_by:
                own.setdefault(column, set()).update(labels)
        rows[model] = (table, own)
    for table, by_column in read.items():  # a table the walk reads that no model names
        if table not in owners:
            copied = {column: set(labels) for column, labels in by_column.items()}
            short = table.rsplit(".", 1)[-1]
            rows[table if short in rows else short] = (table, copied)

    resources = []
    for model_id in sorted(rows):
        table, listing = rows[model_id]
        in_catalog = _found_columns(catalog, table)
        if in_catalog is not None:
            typed = _as_catalog_spells(in_catalog, listing)
        else:
            typed = {name: (None, set(labels)) for name, labels in _one_spelling(listing).items()}
        listed = [
            SemanticColumn(
                name=name,
                data_type=None if data_type is None else _type_name(data_type),
                required_by=sorted(labels),
            )
            for name, (data_type, labels) in sorted(typed.items())
        ]
        resources.append(
            SemanticResource(semantic_model_id=model_id, relation=table, columns=listed)
        )
    return Contract(
        semantic=SemanticContract(
            producer=Producer(version=__version__),
            packages=[
                SemanticPackage(
                    package_id=package.name,
                    namespace=package.name,
                    semantic_hash=semantic_hash(package),
                    resources=resources,
                )
            ],
        )
    )


def read_column_catalog(warehouse: Any, tables: Sequence[str]) -> dict[str, dict[str, str]]:
    """Each table's columns and their types, from a DuckDB catalog through one open connection
    (the export reads only column types and whether a named column exists; no rows). A table that
    is not found once, or whose read fails, is left out, so its columns are kept unchecked."""
    found: dict[str, dict[str, str]] = {}
    for table in tables:
        parts = relation_parts(table)
        if parts is None:
            continue
        database = parts[0] if len(parts) == 3 else None
        schema, name = (parts[-2], parts[-1]) if len(parts) > 1 else ("main", parts[0])
        try:
            rows = warehouse.query(_CATALOG_SQL, parameters=[database, schema, name])
        except Exception:  # a catalog that cannot be read leaves the table unchecked
            continue
        relations = {(r["database_name"], r["schema_name"], r["table_name"]) for r in rows}
        if len(relations) != 1:
            continue
        found[table] = {str(r["column_name"]): str(r["data_type"]) for r in rows}
    return found


_CATALOG_SQL = (
    "SELECT database_name, schema_name, table_name, column_name, data_type "
    "FROM system.main.duckdb_columns() "
    "WHERE system.main.lower(database_name) = "
    "system.main.lower(coalesce(?, system.main.current_database())) "
    "AND system.main.lower(schema_name) = system.main.lower(?) "
    "AND system.main.lower(table_name) = system.main.lower(?)"
)


def _found_columns(catalog: ColumnCatalog | None, table: str) -> Mapping[str, str] | None:
    return None if catalog is None else catalog.get(table)


def _as_catalog_spells(
    found: Mapping[str, str], listing: Mapping[str, set[str]]
) -> dict[str, tuple[str | None, set[str]]]:
    """A found table's columns, each under the package's own spelling with the catalog's type:
    a name the table lacks is dropped, the catalog is matched without regard
    to letter case as 0.3.8 matched it, and names that spell one column in two letter cases are
    listed once, under the first in sorted order, with the definitions of both."""
    out: dict[str, tuple[str | None, set[str]]] = {}
    spelling: dict[str, str] = {}
    for name in sorted(listing):
        spelled = _spelled(found, name)
        if spelled is None:
            continue
        listed = spelling.setdefault(spelled, name)
        out.setdefault(listed, (found[spelled], set()))[1].update(listing[name])
    return out


def _one_spelling(listing: Mapping[str, set[str]]) -> dict[str, set[str]]:
    """With no catalog to spell them, names that differ only in letter case are listed once, under
    the first in sorted order, with the definitions of all: both gates and
    ``diff_semantic_contract`` compare column names without letter case, and refuse a row that
    lists one name twice."""
    out: dict[str, set[str]] = {}
    spelling: dict[str, str] = {}
    for name in sorted(listing):
        out.setdefault(spelling.setdefault(name.casefold(), name), set()).update(listing[name])
    return out


def _spelled(found: Mapping[str, str], name: str) -> str | None:
    """The catalog's column for a name: the same spelling, else the one column that differs from
    it only in letter case."""
    if name in found:
        return name
    same = [column for column in found if column.lower() == name.lower()]
    return same[0] if len(same) == 1 else None


def _type_name(data_type: str) -> str:
    """A catalog type as 0.3.8 wrote it: lower case, ``timestamp_tz`` for a zoned timestamp."""
    lowered = data_type.lower()
    return "timestamp_tz" if lowered == "timestamp with time zone" else lowered
