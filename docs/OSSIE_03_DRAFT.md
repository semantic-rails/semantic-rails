# Apache Ossie 0.3 draft interchange

Experimental, for review before the spec locks. This targets **Semantic Rails 0.4.2** and
one [Apache Ossie core snapshot](https://github.com/apache/ossie/tree/7cc85d154536725ca60d2760f281cf222e5b77de/core-spec)
at `7cc85d154536725ca60d2760f281cf222e5b77de`. The version string `0.3.0.dev0` spans
incompatible drafts. This adapter only exchanges semantic models. It implements no query interface.

## Try it from a checkout

```python
import yaml
from semantic_rails import load_package
from semantic_rails.interop.ossie import export_ossie, import_ossie


def exchange(folder):
    model, outgoing = export_ossie(load_package(folder))
    text = yaml.safe_dump(model, sort_keys=False)
    files, incoming = import_ossie(yaml.safe_load(text))
    return text, files, outgoing + incoming
```

Both directions check the document against the pinned JSON Schema offline. The
[schema and examples](../tests/interop/fixtures/README.md) stay out of the wheel.
Outside the checkout pass `schema_path=` with the identical schema file to both functions.
A different digest, invalid model shape, conflicting extension or invalid package raises
`ValueError`. Schema validation alone cannot establish SQL equivalence or data integrity.

Import returns relative file names mapped to YAML text, checked with the package loader.
Review the warnings (`code`, `path`, `detail`) and definitions before saving to an empty
directory. No warehouse is opened. Use `warehouse=` and `schema=` to select the target
for a foreign model (defaults `duckdb`, `main`). Check the resulting keys and clocks
against the physical tables before using the package.

## What survives

This revision [renames custom_extensions](https://github.com/apache/ossie/blob/7cc85d154536725ca60d2760f281cf222e5b77de/core-spec/spec.md#version-history)
to `nonportable_extensions` and rejects the previous spelling. A single root entry with
`vendor_name: SEMANTIC_RAILS` carries a JSON object in `data`. Its `format` is `0.4.2`.
`definitions` holds the parsed package, graph, models and metric files. `governance`
records each measure's class, allowed operations and group and period additivity.
`sha256` identifies the loaded definitions. The package folder must remain available
during export so declared ownership can be distinguished from inherited values.

On import the declarations must load and reproduce the full document, including the
governance summary and digest. A mismatch fails closed. This consistency check provides
no authentication. Treat model files as untrusted input. The extension includes internal
definitions and owner IDs, so review the entire document before sharing it.
Formatting, comments, tests and local database files are outside the exchange.
Connection settings are excluded with an `excluded` warning and refused on import.

For a foreign model, keep the input dictionary alongside the package (`retain_original`).
`export_ossie(package, original=doc)` checks that importing it still produces the same
definitions and returns a copy of that document, including every unknown vendor payload,
dialect, AI hint and unsupported expression. A changed package requires manual reconciliation.
Omitting `original` creates a fresh projection from the package alone.

## Gap matrix

`extension` marks declarations with extra semantics, `governance` identifies each measure
class and `extension_only` marks expressions omitted from the portable projection.
Foreign imports flag unsupported elements with `unsupported_*` warnings.

| Element | Portable projection | Preserved detail or import boundary |
| --- | --- | --- |
| Package | One flat root with version, name and datasets | Warehouse, timezone, week start, fill defaults and owner defaults live in definitions. Foreign names are normalized. Collisions can stop import. |
| Model and table | Dataset, description and `source.kind: table` with ordered identifier parts | Unqualified tables inherit schema. Import accepts simple dotted strings and simple name parts. Query strings and literal dots within a part cannot map safely. Unsupported sources are skipped with a warning. No supported table is an error. |
| Fields | Declared dimensions, local clocks, key columns, projected columns and simple derived fields | Source references and numeric arithmetic export. Import accepts simple references, renames and scaling by a numeric literal. Mapped fields become dimensions. Review visibility and type assumptions. |
| Keys | Entity primary key becomes `primary_key`. Ordinary side keys and `unique:` become `unique_keys` | `unique:` asserts row grain without adding an entity. Import takes one such key. Key order, kinds, roles and additional keys remain explicit in definitions. |
| `distinct:` | Fields of the underlying table only | Projection and tuple deduplication precede joins and derived values. No uniqueness or join is claimed for that raw table. |
| Relationships | Direct equality to a primary model, by field name, with ordered pairs and ManyToOne or OneToOne | Import reverses OneToMany and maps unambiguous primary targets to local keys. Verify integrity. Graph links, optionality, bridges, roles, routes, disallowed names and shared models remain in definitions. |
| Clocks and coverage | Local clocks mark `dimension.is_time` | Import honors explicit flags and temporal datatype defaults. Clock selection, borrowing, pins, calendar settings and `as_of` stay in definitions. |
| Snapshots and dated lookups | Source fields only for snapshot values, no timeless relationship for `valid:` | Keep snapshot member, cadence, gap filling, first/last and half-open validity intervals. Never aggregate balances across time or treat a historical key as globally unique. |
| Measures | Dataset metrics for simple counts, distinct counts, sums, averages, extrema and medians | Event count, additive flow, intensive, distinct, snapshot and non-additive rules stay in governance. Retain `allow`, units, empty groups, filters, internal flags and gaps. Restricted non-additive sums stay extension-only. |
| Metrics | Direct aliases of portable measures use model-level `AGG(dataset.metric)` | Foreign single aggregates become measures. COUNT of a field counts non-null rows. SUM imports with blank empty behavior. Review inferred governance. |
| Formulas | No approximation of multi-stage calculations | Keep per-grain statistics, `for`, filters, ratios, rolling and cumulative windows, previous, share partitions and conversion events, matching keys and windows as authored. |
| Metadata | Model and metric descriptions, metric `display_name` and tags in `ai_context` | Preserve declared `business_owner`, `technical_owner`, inherited defaults and `label` separately. Foreign AI context, type hints, extended metadata and vendor data travel with the original document. |
| Expressions | `expression.sql` means `OSSIE_SQL_2026` | Import prefers the target engine in `nonportable_dialects`, then `sql`, then `ANSI_SQL`. An entry named `OSSIE_SQL_2026` is opaque. Unsupported selected expressions warn instead of running arbitrary SQL. |

## Recheck at 0.3.0

- Repin the release commit, schema bytes, version constant, notices and examples together.
  Check flat-root requirements, table source kinds and [multi-file models](https://github.com/apache/ossie/pull/827).
- Recheck vendor data shape, JSON restrictions, dialect precedence and
  [case matching](https://github.com/apache/ossie/pull/712). Compare the portable grammar,
  identifier quoting, true division, rounding, NULL behavior and date-part semantics.
- Verify field versus source resolution, duplicate key rules, cardinality defaults,
  dataset versus model metric scope, `source.column` and `AGG` on measure relations.
- Review temporal defaults, [spatial roles](https://github.com/apache/ossie/pull/962),
  [extended metadata](https://github.com/apache/ossie/pull/880) and AI context.
  These proposals are review points only.
- Run `uv run pytest tests/interop/test_ossie_03.py` against the new fixtures and check
  the portable projection with extensions removed. Review every warning before widening support.
