# Public Contracts

Semantic Rails writes two documents for the tools that build on a package, such as the dbt and
SQLMesh contract packages: the validation contract (format version 1) and the metric document
(version 2). The engine is their only producer: an integration reads them, and never parses a
package's YAML itself.

| Schema | What it describes |
|---|---|
| `semantic_contract.v1.json` | The validation contract: each model's relation and the columns the package reads |
| `validation_report.v1.json` | The report envelope a validator writes |
| `metric_portability.v2.json` | The metric document: each measure and metric, read from the package alone |

The three schemas ship inside the wheel, in `semantic_rails/contracts/`; the two version 1 schemas
are also copied, byte for byte, under `schemas/`.

## Writing them

```python
import semantic_rails

package = semantic_rails.load_package("examples/pigeon")
contract = semantic_rails.export_contract(package, physical_types=False)
metrics = semantic_rails.export_contract(package, format="metrics")
print(contract.semantic.producer.version)
```

The command line prints the same JSON:

```bash
semantic-rails export-contract --path examples/pigeon --output contract.json
semantic-rails export-contract --path examples/pigeon --format metrics
```

The contract lists one resource per model: its `semantic_model_id`, its `relation`, and each column
the package reads, with `required_by` naming each definition that names it, that reads it from a
table holding a measure or a link, or that reads it as a table's own key of an entity.
For a model-level `unique` declaration, the physical columns that identify a row carry
`key:<model>.unique`, including the inputs of a derived key column. Each column in a
`distinct` projection carries `distinct:<model>` because the entire tuple determines
which lookup rows survive. `semantic_hash` is
`sha256:` and the digest of the package's parsed definitions; the metric document carries the same hash.

With `physical_types=True` (the default) and a DuckDB connection, the export reads the column
catalog read-only and adds each column's `data_type`. A connection that is missing or cannot be
opened leaves the types out; the export never fails for it. The metric document reads no
warehouse.

## The names the contract packages import

`semantic_rails.contracts` keeps the names the dbt and SQLMesh contract packages import:

- `export_semantic_contract(path, physical_types=True)`: the contract as a plain dict, the JSON dump
  of `export_contract`.
- `export_metric_portability(path)`: the metric document as a plain dict.
- `load_contract(name)` and `contract_path(name)`: one of the two version 1 schemas, by file name.
- `load_contract_fixture("metric_portability.v1.json")`: the conformance corpus the contract
  packages check against.
- `CONTRACT_FORMAT_VERSION`: the contract's format version, 1.

A path that does not load raises `PackageInvalid`, as `load_package` does.

An integration owns an optional `binding` object of its own. Its schema composes with
`semantic_contract.v1.json` and narrows the extension for its framework; the engine never writes or
reads a binding.
