"""Translate a closed subset of core models into package declarations."""

import re

from semantic_rails.grammar import RESERVED
from semantic_rails.package_files import valid_metadata_text

from ._exchange import EXTENSIONS, Doc, Warning

_ID = r"[a-zA-Z_][a-zA-Z_0-9]*"
_COLUMN = rf'(?:{_ID}|"{_ID}")'
_AGGREGATE = re.compile(
    rf"(count|sum|min|max|avg|median)\s*\(\s*(distinct\s+)?(?:({_ID})\.)?({_ID}|\*)\s*\)",
    re.I | re.ASCII,
)


def _name(value: str) -> str:
    name = re.sub("[^a-z0-9_]", "_", value.lower())
    return name if name and name[0].isalpha() and name not in RESERVED else "ossie_" + name


def _sql(item: Doc, engine: str, warnings: list[Warning]) -> str:
    expression = item["expression"]
    variants = expression.get("nonportable_dialects", [])
    if engine in {"motherduck", "ducklake"}:
        engine = "duckdb"
    dialects = {v["dialect"].upper(): v["expression"] for v in variants}
    if len(dialects) != len(variants):
        raise ValueError("Ambiguous dialect")
    chosen = dialects.get(engine.upper()) or expression.get("sql") or dialects.get("ANSI_SQL", "")
    if variants:
        warnings.append(Warning("dialect", item["name"], "Retain original expressions"))
    return chosen.strip()


def _description(source: Doc, target: Doc) -> None:
    text = source.get("description", "")
    if text and len(text) <= 500 and "\n" not in text and "\r" not in text:
        target["description"] = text


def _context(item: Doc, path: str, warnings: list[Warning]) -> None:
    for key in ("ai_context", EXTENSIONS, "extended_metadata", "datatype"):
        if key in item:
            warnings.append(Warning("retain_original", path, key))


def _fields(ds: Doc, model: Doc, engine: str, warnings: list[Warning]) -> dict[str, str]:
    fields: dict[str, str] = {}
    seen = set()
    for field in ds.get("fields", []):
        name = field["name"]
        path = f"{ds['name']}.{name}"
        _context(field, path, warnings)
        if name.lower() in seen:
            raise ValueError("Duplicate field")
        seen.add(name.lower())
        sql = _sql(field, engine, warnings)
        if sql.startswith("(") and sql.endswith(")"):
            sql = sql[1:-1].strip()
        # A source column, or a simple scale by a positive decimal literal.
        match = re.fullmatch(rf"({_COLUMN})(?:\s*([*/])\s*([0-9]+(?:\.[0-9]+)?))?", sql)
        if not match or not re.fullmatch(_ID, name) or name.lower() in RESERVED:
            warnings.append(
                Warning("unsupported_field", path, "Keep original expression and metadata")
            )
            continue
        column, op, scale = match.groups()
        if column.lower() in {
            "true",
            "false",
            "null",
            "current_date",
            "current_time",
            "current_timestamp",
        }:
            warnings.append(Warning("unsupported_field", path, "Literal or time function"))
            continue
        if op == "/" and not scale.strip("0."):
            warnings.append(Warning("unsupported_field", path, "Zero divisor"))
            continue
        if column.strip('"') != name or op:
            model.setdefault("derived", {})[name] = sql
        fields[name.lower()] = name
        model.setdefault("dimensions", []).append(name)
        temporal = field.get("datatype") in {"Date", "DateTime", "DateTimeTz", "Time"}
        if field.get("dimension", {}).get("is_time", temporal):
            if op:
                warnings.append(Warning("unsupported_clock", path, "Computed time"))
            else:
                model.setdefault("clocks", []).append(name)
    return fields


def _columns(fields: dict[str, str], names: list[str]) -> list[str]:
    return [fields[n.lower()] for n in names] if all(n.lower() in fields for n in names) else []


def _relationships(
    doc: Doc, models: Doc, fields: Doc, entities: list[str], warnings: list[Warning]
):
    for rel in doc.get("relationships", []):
        _context(rel, rel["name"], warnings)
        left, right = rel["from"].lower(), rel["to"].lower()
        if left not in fields or right not in fields:
            warnings.append(Warning("unsupported_relationship", rel["name"], "Unknown dataset"))
            continue
        a = _columns(fields[left], rel["from_columns"])
        b = _columns(fields[right], rel["to_columns"])
        if rel.get("cardinality") == "OneToMany":
            left, right, a, b = right, left, b, a
        entity = _name(right)
        key = " + ".join(a)
        keys = models[left].setdefault("keys", {})
        if (
            not a
            or len(a) != len(b)
            or left == right
            or entity not in entities
            or models[right]["keys"].get(" + ".join(b)) != f"primary {entity}"
            or key in keys
            or any(v.endswith(" " + entity) for v in keys.values())
            or (set(a) == set(b) and a != b)
        ):
            warnings.append(
                Warning("unsupported_relationship", rel["name"], "No direct key pairing")
            )
            continue
        kind = "unique" if rel.get("cardinality") == "OneToOne" else "foreign"
        keys[key] = f"{kind} {entity}"
        warnings.append(
            Warning("relationship", rel["name"], "Local key only. Verify integrity and routes")
        )


def _measure(sql: str, scope: str | None, models: Doc, fields: Doc) -> tuple[str, str] | None:
    match = _AGGREGATE.fullmatch(sql)
    if not match:
        return None
    function, distinct, qualifier, field = match.groups()
    function = function.lower()
    qualifier = qualifier.lower() if qualifier else None
    ds = scope or qualifier
    if ds is None or ds not in models:
        return None
    if field == "*":
        return (
            (ds, "count()")
            if scope and not qualifier and function == "count" and not distinct
            else None
        )
    if scope and qualifier:
        if (
            qualifier != "source"
            or "source" in fields[ds]
            or field.lower() in RESERVED
            or field.lower() in {name.lower() for name in models[ds].get("derived", {})}
            or distinct
        ):
            return None
        column = field
    else:
        column = fields[ds].get(field.lower())
        if not column:
            return None
    if distinct:
        if function != "count":
            return None
        for key, value in models[ds].get("keys", {}).items():
            if column in key.split(" + "):
                if column != key:
                    return None
                column = value.split()[1]
                break
        return ds, f"count_distinct({column})"
    if function == "count":
        return ds, f"count() where {column} is not null"
    return ds, f"{function}({column})"


def _metadata(metric: Doc, line: str) -> Doc:
    value = {"is": line}
    if valid_metadata_text(metric.get("display_name", "")):
        value["label"] = metric["display_name"]
    _description(metric, value)
    return value


def _metrics(doc: Doc, models: Doc, fields: Doc, engine: str, warnings: list[Warning]) -> Doc:
    scopes = [(ds["name"].lower(), ds) for ds in doc["datasets"]]
    seen = set()
    scoped: dict[tuple[str, str], str] = {}
    aliases: Doc = {}
    for scope, parent in [*scopes, (None, doc)]:
        for metric in parent.get("metrics", []):
            _context(metric, metric["name"], warnings)
            name = _name(metric["name"])
            sql = _sql(metric, engine, warnings)
            reference = re.fullmatch(rf"agg\(({_ID})\.({_ID})\)", sql, re.I | re.ASCII)
            if reference and scope is None and name not in seen:
                dataset, target = reference.groups()
                if measure := scoped.get((dataset.lower(), target.lower())):
                    aliases[name] = _metadata(metric, measure)
                    seen.add(name)
                    continue
            parsed = _measure(sql, scope, models, fields)
            if not parsed or name in seen:
                warnings.append(
                    Warning("unsupported_metric", metric["name"], "Retain original metric")
                )
                continue
            seen.add(name)
            table, line = parsed
            if scope:
                scoped[scope, metric["name"].lower()] = name
            value = _metadata(metric, line)
            if line.startswith("sum("):
                value["empty"] = "blank"
            models[table].setdefault("measures", {})[name] = value
            warnings.append(Warning("measure", name, "Check inferred governance and empty groups"))
    return aliases


def translate(doc: Doc, warehouse: str, schema: str) -> tuple[Doc, list[Warning]]:
    package = {"package": _name(doc["name"]), "warehouse": warehouse, "schema": schema}
    models: Doc = {}
    fields: Doc = {}
    entities: list[str] = []
    warnings = [
        Warning("projection", doc["name"], "Review names, field visibility, types and time roles")
    ]
    _context(doc, doc["name"], warnings)
    names = set()
    for ds in doc["datasets"]:
        _context(ds, ds["name"], warnings)
        name = ds["name"].lower()
        if _name(name) in names:
            raise ValueError("Dataset name collision")
        names.add(_name(name))
        source = ds["source"]
        parts = source.split(".") if isinstance(source, str) else source["identifier"]
        if not all(re.fullmatch(_ID, p) for p in parts):
            warnings.append(Warning("unsupported_source", name, "Expected simple table name parts"))
            continue
        model: Doc = {"table": ".".join(parts)}
        models[name] = model
        _description(ds, model)
        fields[name] = _fields(ds, model, warehouse, warnings)
        primary = _columns(fields[name], ds.get("primary_key", []))
        if primary:
            entities.append(_name(name))
            model["keys"] = {" + ".join(primary): f"primary {_name(name)}"}
        elif "primary_key" in ds:
            warnings.append(Warning("unsupported_key", name, "Unmapped primary key"))
        for key in ds.get("unique_keys", []):
            columns = _columns(fields[name], key)
            if not columns or "unique" in model:
                warnings.append(Warning("unsupported_key", name, "Unmapped unique key"))
            else:
                model["unique"] = columns
    if not models:
        raise ValueError("No supported table sources")
    _relationships(doc, models, fields, entities, warnings)
    aliases = _metrics(doc, models, fields, warehouse, warnings)
    files = {f"models/{_name(n)}.yml": model for n, model in models.items()}
    if aliases:
        files["metrics/aliases.yml"] = aliases
    return {"package.yml": package, "graph.yml": {"entities": entities}, **files}, warnings
