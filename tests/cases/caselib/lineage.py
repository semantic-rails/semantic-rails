"""The lineage check: do the tables and columns a reply names equal what DuckDB's binder says its SQL reads?

  enough       with only the columns the reply names left in view, every statement still binds
  needed       with any one named column hidden, at least one statement no longer binds
  the proof    the answer statement returns the same rows from the named columns alone as from the
               whole dataset. This catches the method's one known flaw: an inner query that reuses an
               outer name can still bind after its own column is hidden, to the wrong table.
  a second     when the proof fails, sqlglot (if it is installed) resolves each column to its table by
  opinion      scope and decides; without it the case is reported as a failure of the check itself.

The engine's SQL is executed here and shown in a report for reading. Its text is never compared with
anything.

Only DuckDB's binder is asked. On PostgreSQL and ClickHouse the runner compares the reply's two
lineage fields with each other and does not ask the warehouse."""

from __future__ import annotations

import contextlib
import itertools
import pathlib
import re
from typing import Any

REAL = "__cases_real"


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class CannotCheck(Exception):
    """The check itself could not be made (the SQL does not bind at all, or holds a *)."""


class Shadow:
    """A copy of one DuckDB file made of views, whose columns can be hidden."""

    def __init__(
        self, database: pathlib.Path, schema: str | None = None, timezone: str = "UTC"
    ) -> None:
        import duckdb

        self.duckdb = duckdb
        probe = duckdb.connect(str(database), read_only=True)
        try:
            self.catalog = probe.execute("select current_database()").fetchone()[0]
            self.default_schema = probe.execute("select current_schema()").fetchone()[0]
            rows = probe.execute(
                "select table_schema, table_name, column_name from information_schema.columns "
                "where table_catalog = current_database() order by table_schema, table_name, ordinal_position"
            ).fetchall()
        finally:
            probe.close()
        self.columns: dict[tuple[str, str], list[str]] = {}
        for schema, table, column in rows:
            self.columns.setdefault((schema, table), []).append(column)
        self.con = duckdb.connect(":memory:")
        self.con.execute(
            f"ATTACH '{str(database).replace(chr(39), chr(39) * 2)}' AS {REAL} (READ_ONLY)"
        )
        schemas = sorted({schema for schema, _ in self.columns})
        taken = {
            name.casefold() for name in [*schemas, self.catalog, REAL, "memory", "system", "temp"]
        }
        shadow_catalog = "cases_shadow"
        while shadow_catalog.casefold() in taken:
            shadow_catalog += "_"
        self.shadow_catalog = shadow_catalog
        self.view_catalogs = [shadow_catalog]
        # A three-part name written with the file's own catalog bound before; it still does, through a
        # second copy of the views under that name, unless that name is also a schema's (it cannot be
        # attached then without making every schema-qualified name ambiguous again).
        if self.catalog.casefold() not in {
            name.casefold() for name in [*schemas, REAL, "system", "temp"]
        }:
            self.view_catalogs.append(self.catalog)
        for catalog in self.view_catalogs:
            if catalog != "memory":
                self.con.execute(f"ATTACH ':memory:' AS {quote(catalog)}")
            for schema in schemas:
                self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {quote(catalog)}.{quote(schema)}")
        # Bare table names bind to the dataset's own schema, as in the engine's session.
        home = (
            schema
            if schema in schemas
            else (
                self.default_schema
                if self.default_schema in schemas
                else (schemas[0] if schemas else self.default_schema)
            )
        )
        self.home = home
        self.con.execute(f"USE {quote(self.shadow_catalog)}.{quote(home)}")
        self.con.execute(f"SET TimeZone = '{timezone}'")
        self.show_all()

    def close(self) -> None:
        self.con.close()

    def expose(self, key: tuple[str, str], columns: list[str]) -> None:
        schema, table = key
        projection = ", ".join(quote(c) for c in columns) or "1 AS __cases_only_rows"
        for catalog in self.view_catalogs:
            self.con.execute(
                f"CREATE OR REPLACE VIEW {quote(catalog)}.{quote(schema)}.{quote(table)} AS "
                f"SELECT {projection} FROM {REAL}.{quote(schema)}.{quote(table)}"
            )

    def show_all(self) -> None:
        for key, columns in self.columns.items():
            self.expose(key, columns)

    def resolve(self, name: str) -> tuple[str, str] | None:
        """A table name as SQL or a reply writes it -> (schema, table) of this dataset, or None."""
        parts = [part.strip().strip('"').strip("`") for part in name.split(".")]
        if parts and parts[0] == REAL:
            parts = [self.catalog, *parts[1:]]
        table = parts[-1]
        schema = parts[-2] if len(parts) >= 2 else self.home
        for key in self.columns:
            if key[0].casefold() == schema.casefold() and key[1].casefold() == table.casefold():
                return key
        return None

    def binds(self, sql: str, args: Any = None) -> str | None:
        """None when the statement binds; otherwise DuckDB's own first line."""
        try:
            if args is None:
                self.con.execute("EXPLAIN " + sql)
            else:
                self.con.execute("EXPLAIN " + sql, args)
            return None
        except self.duckdb.Error as error:
            self._settle()
            return str(error).splitlines()[0][:300]

    def _parse(self, sql: str) -> dict:
        """DuckDB's own parse of a statement, as JSON. It reads a statement with bind parameters too."""
        import json

        try:
            tree = json.loads(self.con.execute("select json_serialize_sql(?)", [sql]).fetchone()[0])
        except self.duckdb.Error as error:
            self._settle()
            raise CannotCheck(
                "DuckDB could not parse the statement: " + str(error).splitlines()[0][:200]
            ) from None
        if tree.get("error"):
            raise CannotCheck(
                "DuckDB could not parse the statement: " + str(tree.get("error_message"))[:200]
            )
        return tree

    def _settle(self) -> None:
        with contextlib.suppress(self.duckdb.Error):
            self.con.execute("ROLLBACK")

    def placeholders(self, sql: str) -> list[str]:
        """The statement's bind parameters as DuckDB names them, each once: "1", "2", ... for ? and $1,
        or the name for $name."""
        found: list[str] = []

        def walk(node) -> None:
            if isinstance(node, dict):
                if node.get("class") == "PARAMETER":
                    name = str(node.get("identifier"))
                    if name not in found:
                        found.append(name)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(self._parse(sql))
        return found

    def runs(self, sql: str, args: Any = None) -> str | None:
        """None when the statement runs to its last row; otherwise DuckDB's own first line."""
        try:
            (self.con.execute(sql) if args is None else self.con.execute(sql, args)).fetchall()
            return None
        except self.duckdb.Error as error:
            self._settle()
            return str(error).splitlines()[0][:300]

    def tables_of(self, sql: str) -> tuple[set[tuple[str, str]], list[str]]:
        """The dataset's tables a statement names (DuckDB's parser), and names that are not tables of it.
        A name the statement itself defines (WITH w AS ...) is not a table."""
        named: list[tuple[str, str, str]] = []
        own: set[str] = set()

        def walk(node) -> None:
            if isinstance(node, dict):
                if node.get("type") == "BASE_TABLE":
                    named.append(
                        (
                            node.get("catalog_name") or "",
                            node.get("schema_name") or "",
                            node.get("table_name") or "",
                        )
                    )
                if "cte_map" in node:
                    own.update(
                        entry.get("key") for entry in (node["cte_map"] or {}).get("map", []) or []
                    )
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(self._parse(sql))
        found: set[tuple[str, str]] = set()
        unknown: list[str] = []
        for catalog, schema, table in named:
            if not schema and table in own:
                continue
            name = ".".join(part for part in (catalog, schema, table) if part)
            key = self.resolve(name)
            if key is None:
                if name not in unknown:
                    unknown.append(name)
            else:
                found.add(key)
        return found, unknown

    def has_star(self, sql: str) -> bool:
        """True when the statement holds a * or a NATURAL or USING join (DuckDB's own parse says)."""
        import json

        tree = json.dumps(self._parse(sql), separators=(",", ":"))
        return (
            '"class":"STAR"' in tree
            or '"ref_type":"NATURAL"' in tree
            or '"using_columns":["' in tree
        )

    def rows(self, sql: str, args: Any = None) -> list[tuple]:
        cursor = self.con.execute(sql) if args is None else self.con.execute(sql, args)
        return cursor.fetchall()


def label(key: tuple[str, str]) -> str:
    return f"{key[0]}.{key[1]}"


_PARAMETER = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
MAX_BINDINGS = 256  # how many ways of laying the values out are tried


def _flat(value: Any) -> list[Any]:
    """A list value is one placeholder per item; any other value is one."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _blocks(params: dict[str, dict[str, Any]], wheres: dict[str, str] | None) -> list[list[Any]]:
    """The values one reading of one condition binds, in placeholder order. A condition's placeholders
    follow its text (region = :region and account_id = :ids), a list one placeholder per item. The
    order the case writes the parameters in, their order by name, and then every other order of a
    condition's few parameters are kept as further layouts, tried only when the first does not fit."""
    blocks: list[list[Any]] = []
    for entity, values in params.items():
        if not values:
            continue
        layouts: list[list[str]] = []
        in_text = [
            name for name in _PARAMETER.findall((wheres or {}).get(entity) or "") if name in values
        ]
        if in_text:
            layouts.append(in_text)
        layouts.append(list(values))
        layouts.append(sorted(values))
        if len(values) <= 4:
            layouts += [list(order) for order in itertools.permutations(values)]
        for names in layouts:
            block = [item for name in names for item in _flat(values[name])]
            if block and block not in blocks:
                blocks.append(block)
    return blocks


def _layouts(blocks: list[list[Any]], length: int) -> list[list[Any]]:
    """Every way of filling `length` placeholders with whole blocks, one after another: a condition is
    read once for each table it restricts, so its block comes once for each. The first block first."""
    found: list[list[Any]] = []

    def fill(sofar: list[Any]) -> None:
        if len(found) >= MAX_BINDINGS:
            return
        if len(sofar) == length:
            if sofar not in found:
                found.append(sofar)
            return
        for block in blocks:
            if len(sofar) + len(block) <= length:
                fill(sofar + block)

    fill([])
    return found


def _kinds(values: Any) -> tuple:
    items = values.values() if isinstance(values, dict) else values
    return tuple(type(item).__name__ for item in items)


def bind_arguments(
    shadow: Shadow,
    sql: str,
    params: dict[str, dict[str, Any]] | None,
    wheres: dict[str, str] | None = None,
) -> Any:
    """What to bind a statement's parameters with: the case's own values.

    A caller's row condition is sent with its values as parameters, never in the SQL text. How a
    placeholder is spelled is the engine's, and so is how often a condition is read in one statement
    (once for each table it restricts). So the runner asks DuckDB which placeholders the statement
    holds and lays the case's values over them: by name where the placeholders carry the parameters'
    names; otherwise one condition's values after another, in each condition's own order, a list one
    placeholder per item. Of the layouts that bind, the first that also runs is taken (a text value
    under a number's placeholder binds, and fails only when a row is read).

    The lineage check needs a binding the statement accepts, not the caller's exact one: which columns
    a statement reads does not depend on the values. Returns None for a statement with no parameter.
    """
    names = shadow.placeholders(sql)
    if not names:
        fault = shadow.binds(sql)
        if fault is not None:
            raise CannotCheck("the statement does not bind against the whole dataset: " + fault)
        return None
    if not params or not any(params.values()):
        raise CannotCheck(
            f"the statement carries {len(names)} bind parameters, and the case's caller_view "
            "passes no value to bind them with"
        )
    candidates: list[Any] = []
    positional = all(name.isdigit() for name in names)
    if positional:
        candidates += _layouts(_blocks(params, wheres), max(int(name) for name in names))
    else:
        by_name: dict[str, Any] = {}
        for values in params.values():
            for name, value in values.items():
                by_name.setdefault(name, value)
        if all(name in by_name and not isinstance(by_name[name], (list, tuple)) for name in names):
            candidates.append({name: by_name[name] for name in names})
        candidates += [
            dict(zip(names, layout, strict=False))
            for layout in _layouts(_blocks(params, wheres), len(names))
        ]
    binding = [candidate for candidate in candidates if shadow.binds(sql, candidate) is None]
    if not binding:
        raise CannotCheck(
            f"the statement carries {len(names)} bind parameters ({', '.join(names[:8])}), and no "
            "layout of the case's values binds them: neither by name, nor one condition's values "
            "after another with a list one placeholder per item"
        )
    if len({kind for candidate in binding for kind in _kinds(candidate)}) == 1:
        return binding[
            0
        ]  # every value is of one type: no layout can put a value under the wrong one
    for candidate in binding:
        if shadow.runs(sql, candidate) is None:
            return candidate
    return binding[0]


def discover(shadow: Shadow, statements: list[tuple[str, Any]]) -> dict[str, list[str]]:
    """Every column the statements read, found one at a time: the slow way, for a failure report."""
    found: dict[str, list[str]] = {}
    shadow.show_all()
    for sql, args in statements:
        tables, _unknown = shadow.tables_of(sql)
        for key in sorted(tables):
            every = shadow.columns[key]
            read = found.setdefault(label(key), [])
            for column in every:
                shadow.expose(key, [c for c in every if c != column])
                if shadow.binds(sql, args) is not None and column not in read:
                    read.append(column)
            shadow.expose(key, every)
    return {table: sorted(columns) for table, columns in sorted(found.items())}


def second_opinion(shadow: Shadow, statements: list[str]) -> dict[str, list[str]] | None:
    """The columns each table gives, by sqlglot's scopes. None when sqlglot is not there or cannot say."""
    try:
        import sqlglot
        from sqlglot import exp
        from sqlglot.optimizer.qualify import qualify
        from sqlglot.optimizer.scope import traverse_scope
    except ImportError:
        return None
    schema: dict[str, dict[str, dict[str, str]]] = {}
    for (name, table), columns in shadow.columns.items():
        schema.setdefault(name, {})[table] = {column: "text" for column in columns}
    found: dict[str, set[str]] = {}
    try:
        for sql in statements:
            tree = qualify(
                sqlglot.parse_one(sql, read="duckdb"),
                schema=schema,
                db=shadow.home,
                dialect="duckdb",
                validate_qualify_columns=False,
                quote_identifiers=False,
            )
            for scope in traverse_scope(tree):
                for column in scope.columns:
                    source = scope.sources.get(column.table)
                    if isinstance(source, exp.Table):
                        key = shadow.resolve(
                            ".".join(part for part in (source.db, source.name) if part)
                        )
                        if key is not None:
                            found.setdefault(label(key), set()).add(column.name)
                for source in scope.sources.values():
                    if isinstance(source, exp.Table):
                        key = shadow.resolve(
                            ".".join(part for part in (source.db, source.name) if part)
                        )
                        if key is not None:
                            found.setdefault(label(key), set())
    except Exception:  # noqa: BLE001  (a statement sqlglot cannot read: it has no opinion)
        return None
    return {table: sorted(columns) for table, columns in sorted(found.items())}


def check(
    database: pathlib.Path,
    schema: str | None,
    timezone: str,
    sql: str,
    also: list[str],
    tables_read: dict[str, list[str]],
    params: dict[str, dict[str, Any]] | None,
    prove: bool,
    wheres: dict[str, str] | None = None,
) -> list[str]:
    """The lines of what is wrong, empty when the reply's lineage is the binder's."""
    problems: list[str] = []
    shadow = Shadow(database, schema, timezone)
    try:
        texts = [sql] + [text for text in also if text and text != sql]
        for text in texts:
            if shadow.has_star(text):
                raise CannotCheck(
                    "a statement holds a * or a NATURAL or USING join: the knock-out is not exact for it"
                )
        statements = [(text, bind_arguments(shadow, text, params, wheres)) for text in texts]

        named: dict[tuple[str, str], list[str]] = {}
        for table, columns in tables_read.items():
            key = shadow.resolve(table)
            if key is None:
                problems.append(f"tables_read names {table}, which is not a table of the dataset")
                continue
            missing = [c for c in columns if c not in shadow.columns[key]]
            if missing:
                problems.append(
                    f"tables_read gives {table} the columns {missing}, which the table does not have"
                )
            named.setdefault(key, [])
            named[key] += [c for c in columns if c in shadow.columns[key] and c not in named[key]]

        in_sql: set[tuple[str, str]] = set()
        for text, _args in statements:
            tables, unknown = shadow.tables_of(text)
            in_sql |= tables
            for name in unknown:
                problems.append(f"the SQL names {name}, which is not a table of the dataset")
        if in_sql != set(named):
            problems.append(
                "tables: the SQL reads "
                + (", ".join(sorted(map(label, in_sql))) or "none")
                + "; tables_read names "
                + (", ".join(sorted(map(label, named))) or "none")
            )

        def narrow() -> None:
            for key, every in shadow.columns.items():
                shadow.expose(key, named.get(key, every))

        narrow()
        enough = True
        for text, args in statements:
            fault = shadow.binds(text, args)
            if fault is not None:
                enough = False
        if enough:
            for key, columns in sorted(named.items()):
                for column in columns:
                    shadow.expose(key, [c for c in columns if c != column])
                    if all(shadow.binds(text, args) is None for text, args in statements):
                        problems.append(
                            f"tables_read names {label(key)}.{column}, which no statement of the "
                            "call reads (every statement still binds with it hidden)"
                        )
                    shadow.expose(key, columns)
        if enough and prove and not problems:
            shadow.show_all()
            try:
                whole = sorted(map(repr, shadow.rows(statements[0][0], statements[0][1])))
            except shadow.duckdb.Error as error:
                raise CannotCheck(
                    "the answer statement binds and does not run on the whole dataset with the "
                    "case's values bound: " + str(error).splitlines()[0][:200]
                ) from None
            narrow()
            try:
                alone = sorted(map(repr, shadow.rows(statements[0][0], statements[0][1])))
            except shadow.duckdb.Error as error:
                alone = ["error: " + str(error).splitlines()[0][:200]]
            if whole != alone:
                opinion = second_opinion(shadow, [text for text, _ in statements])
                want = {label(key): sorted(columns) for key, columns in sorted(named.items())}
                if opinion is None:
                    problems.append(
                        "the check itself failed (an oracle failure): the statement binds with only the "
                        "named columns in view, yet returns other rows from them than from the whole "
                        "dataset, and sqlglot is not installed (or cannot read the statement) to decide"
                    )
                elif opinion != want:
                    problems.append(
                        "the named columns are not what the SQL reads. By scope (sqlglot), the SQL reads "
                        f"{opinion}; the reply names {want}"
                    )
        if not enough or any("no statement" in p or "tables:" in p for p in problems):
            binder = discover(shadow, statements)
            want = {label(key): sorted(columns) for key, columns in sorted(named.items())}
            problems.append(f"the binder found   {binder}")
            problems.append(f"the result named   {want}")
            if not enough:
                lacking = {
                    table: [c for c in columns if c not in want.get(table, [])]
                    for table, columns in binder.items()
                }
                lacking = {table: columns for table, columns in lacking.items() if columns}
                problems.insert(0, f"tables_read leaves out columns the SQL reads: {lacking}")
    except CannotCheck as error:
        problems.append(f"the lineage check could not be made: {error}")
    finally:
        shadow.close()
    return problems


def union_problems(
    columns: list[str],
    tables_read: dict[str, list[str]],
    physical_lineage: dict[str, dict[str, list[str]]],
) -> list[str]:
    """tables_read against the union of physical_lineage, table by table and column by column."""
    problems: list[str] = []
    if list(physical_lineage.keys()) != list(columns):
        problems.append(
            f"physical_lineage has an entry for {list(physical_lineage.keys())}; the reply's columns are "
            f"{list(columns)} (one entry per result column, in that order)"
        )
    union: dict[str, set[str]] = {}
    for per_column in physical_lineage.values():
        for table, names in (per_column or {}).items():
            union.setdefault(table, set()).update(names or [])
    read = {table: set(names or []) for table, names in tables_read.items()}
    for table in sorted(set(union) | set(read)):
        if table not in read:
            problems.append(f"physical_lineage names {table}; tables_read does not")
        elif table not in union:
            problems.append(f"tables_read names {table}; no entry of physical_lineage does")
        elif union[table] != read[table]:
            only_read = sorted(read[table] - union[table])
            only_union = sorted(union[table] - read[table])
            problems.append(
                f"{table}: tables_read alone has {only_read}; physical_lineage alone has {only_union}"
            )
    for table, names in tables_read.items():
        if list(names or []) != sorted(names or []):
            problems.append(f"tables_read lists the columns of {table} unsorted: {names}")
    if list(tables_read.keys()) != sorted(tables_read.keys()):
        problems.append(f"tables_read lists its tables unsorted: {list(tables_read.keys())}")
    return problems
