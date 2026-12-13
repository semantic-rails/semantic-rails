"""Project only expressions and joins that have a direct core representation."""

from semantic_rails.grammar import Arithmetic, IsNull, Lit, NameRef, Reference, print_tree
from semantic_rails.package_model import LoadedPackage, MeasureDef, MetricDef, ModelDef

from ._exchange import Doc, Warning


def _scalar(node) -> str | None:
    if isinstance(node, Reference) and len(node.steps) == 1:
        return print_tree(node)
    if isinstance(node, Lit) and node.kind == "number":
        return print_tree(node)
    if isinstance(node, Arithmetic):
        left, right = _scalar(node.left), _scalar(node.right)
        if left and right and (node.op != "/" or isinstance(node.right, Lit) and node.right.value):
            return f"({left} {node.op} {right})"
    return None


def _metric(item: MeasureDef | MetricDef, sql: str) -> Doc:
    result: Doc = {"name": item.name, "expression": {"sql": sql}}
    if item.label:
        result["display_name"] = item.label
    if item.description:
        result["description"] = item.description
    if item.tags:
        result["ai_context"] = {"tags": list(item.tags)}
    return result


def _aggregate(model: ModelDef, measure: MeasureDef, fields: dict[str, str]) -> str | None:
    line = measure.tree
    if (
        measure.internal
        or measure.pinned_clock
        or model.snapshot
        or measure.governance.measure_class == "non_additive"
    ):
        return None
    if line.where:
        if line.function == "count" and isinstance(line.where, IsNull) and line.where.negated:
            name = print_tree(line.where.name)
            if name in fields:
                return f"COUNT({name})"
        return None
    if line.function == "count":
        return "COUNT(*)"
    if not isinstance(line.argument, Reference) or len(line.argument.steps) != 1:
        return None
    column = line.argument.steps[0].name
    if line.function == "count_distinct":
        if column not in model.dimensions:
            keys = [k for k in model.keys if (k.role or k.entity) == column]
            if len(keys) != 1 or len(keys[0].columns) != 1:
                return None
            column = keys[0].columns[0]
        if column in fields:
            return f"COUNT(DISTINCT {column})"
    elif line.function in {"sum", "avg", "min", "max", "median"}:
        if column in model.derived and column not in fields:
            return None
        argument = column if column in fields else f"source.{print_tree(line.argument)}"
        if column not in fields and any(f.lower() == "source" for f in fields):
            return None
        return f"{line.function.upper()}({argument})"
    return None


def _dataset(pkg: LoadedPackage, m: ModelDef, warnings: list[Warning]) -> Doc:
    parts = m.table.split(".")
    if len(parts) == 1:
        parts = pkg.schema.split(".") + parts
    ds: Doc = {"name": m.name, "source": {"kind": "table", "identifier": parts}}
    if m.description:
        ds["description"] = m.description
    for feature in (
        "distinct",
        "unique",
        "clocks",
        "snapshot",
        "valid",
        "shared",
        "rollups",
        "as_of",
        "keys",
        "derived",
        "business_owner",
        "technical_owner",
    ):
        if getattr(m, feature):
            warnings.append(Warning("extension", m.file, feature))

    clocks = [c.name for c in m.clocks if not c.borrowed]
    columns = [col for key in m.keys for col in key.columns]
    # Map ordering can change in transit. Only ordered declarations (such as
    # composite key parts) should affect the order of the portable projection.
    names = sorted({*m.dimensions, *clocks, *columns, *m.unique, *m.distinct, *m.derived})
    fields: dict[str, str] = {}
    for name in names:
        expr = _scalar(m.derived[name].value) if name in m.derived else name
        if expr:
            fields[name] = expr
            field: Doc = {"name": name, "expression": {"sql": expr}}
            if name in clocks or name in m.dimensions:
                field["dimension"] = {"is_time": name in clocks}
            ds.setdefault("fields", []).append(field)
        else:
            warnings.append(Warning("extension_only", m.file, name))
    if len({name.lower() for name in fields}) != len(fields):
        raise ValueError("Field names collide in Ossie")

    # A projected or historical lookup need not be unique on its physical source.
    if not m.distinct and not m.valid:
        for key in m.keys:
            if not set(key.columns) <= fields.keys() or len(set(key.columns)) != len(key.columns):
                continue
            if key.kind == "primary":
                ds["primary_key"] = list(key.columns)
            elif key.kind == "unique":
                ds.setdefault("unique_keys", []).append(list(key.columns))
        if m.unique and set(m.unique) <= fields.keys():
            ds.setdefault("unique_keys", []).append(list(m.unique))
    field_names = {f.lower() for f in fields}
    if "unique_keys" in ds:
        ds["unique_keys"].sort()
    for name in sorted(m.measures):
        measure = pkg.measures[name]
        sql = _aggregate(m, measure, fields)
        if sql and name not in field_names:
            ds.setdefault("metrics", []).append(_metric(measure, sql))
        else:
            warnings.append(Warning("extension_only", m.file, name))
        warnings.append(Warning("governance", name, measure.governance.measure_class))
        if measure.business_owner or measure.technical_owner or measure.unit or measure.empty:
            warnings.append(Warning("extension", name, "ownership, unit or empty behavior"))
    return ds


def _relationships(pkg: LoadedPackage, datasets: dict[str, Doc]) -> list[Doc]:
    result = []
    for model in pkg.models.values():
        fields = {f["name"] for f in datasets[model.name].get("fields", [])}
        for key in model.keys:
            target = pkg.graph.entities[key.entity].primary_model
            if (
                not target
                or target == model.name
                or model.valid
                or model.distinct
                or not set(key.columns) <= fields
            ):
                continue
            primary = datasets[target].get("primary_key")
            if not primary or len(primary) != len(key.columns):
                continue
            result.append(
                {
                    "name": f"{model.name}_to_{target}_{key.role or key.entity}",
                    "from": model.name,
                    "to": target,
                    "from_columns": list(key.columns),
                    "to_columns": list(key.columns)
                    if set(primary) == set(key.columns)
                    else list(primary),
                    "cardinality": "OneToOne" if key.kind == "unique" else "ManyToOne",
                }
            )
    if len({rel["name"] for rel in result}) != len(result):
        raise ValueError("Relationship names collide in Ossie")
    return sorted(result, key=lambda rel: rel["name"])


def project(pkg: LoadedPackage) -> tuple[Doc, list[Warning]]:
    warnings = [
        Warning("extension", "package.yml", "settings and ownership"),
        Warning("extension", "graph.yml", "entities, links and routes"),
    ]
    datasets = {m.name: _dataset(pkg, m, warnings) for m in pkg.models.values()}
    doc: Doc = {"version": "0.3.0.dev0", "name": pkg.name, "datasets": list(datasets.values())}
    if relationships := _relationships(pkg, datasets):
        doc["relationships"] = relationships
    for metric in sorted(pkg.metrics.values(), key=lambda item: item.name):
        node = metric.tree
        if (
            isinstance(node, NameRef)
            and not node.where
            and not metric.for_
            and not metric.internal
            and node.name in pkg.measures
        ):
            model = pkg.measures[node.name].model
            if any(item["name"] == node.name for item in datasets[model].get("metrics", [])):
                doc.setdefault("metrics", []).append(_metric(metric, f"AGG({model}.{node.name})"))
                warnings.append(Warning("extension", metric.name, "formula metadata"))
                continue
        warnings.append(Warning("extension_only", metric.name, type(node).__name__))
    return doc, warnings
