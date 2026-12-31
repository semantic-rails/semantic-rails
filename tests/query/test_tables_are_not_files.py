"""A model reads a table or a view of the database. Where DuckDB finds none it looks for a file or an
address of that name, so a name that ends like a file's is refused when the package loads. The
endings are asked of the DuckDB that is installed: a version that adds one fails here."""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import query
from semantic_rails.reports import PackageInvalid
from semantic_rails.sql_identifiers import names_a_file

# The endings of data files, whether DuckDB reads such a file or not.
ENDINGS = """
arrow avro bson csv db db3 ddb delta dta duckdb feather fgb geojson geojsonl geoparquet gml gpkg gpx
h5 hdf5 iceberg ipc json json5 jsonl kml lance log mdb msgpack nc ndjson npy npz ods orc osm parquet
pbf pickle pq psv rds sav shp sqlite sqlite3 sql tab tsv txt vortex wkt xls xlsx xml yaml yml zarr
"""
# DuckDB asks for the extension that reads one of these only where it may load extensions.
OF_AN_EXTENSION = {"avro", "fgb", "gpkg", "shp", "xlsx"}
SINCE_DUCKDB_2 = {"geojson", "geojsonl"}  # refused on each version, so an upgrade changes nothing
MODEL = "table: {table}\ndimensions: [state]\nmeasures:\n  rows: count()\n"


def test_every_ending_that_duckdb_takes_for_a_file_is_refused_and_no_other():
    # Nothing is installed, loaded or fetched: where it needs an extension, DuckDB says so.
    off = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    with duckdb.connect(config=off) as db:

        def taken_for_a_file(ending):
            with pytest.raises(duckdb.Error) as said:
                db.execute(f'SELECT * FROM "no_such.{ending}"')
            return "Table with name" not in str(said.value)

        taken = {ending for ending in ENDINGS.split() if taken_for_a_file(ending)}
        zipped = {ending for ending in taken if taken_for_a_file(f"{ending}.gz")}
    refused = {ending for ending in ENDINGS.split() if names_a_file(f"no_such.{ending}", "duckdb")}
    assert refused == taken | OF_AN_EXTENSION | SINCE_DUCKDB_2
    assert duckdb.__version__.startswith("1.") or taken >= SINCE_DUCKDB_2
    assert "csv" in zipped and all(names_a_file(f"no_such.{e}.gz", "duckdb") for e in zipped)


@pytest.mark.parametrize("scheme", ["az", "gs", "hf", "http", "https", "r2", "s3"])
def test_every_address_is_refused(scheme):
    """Also one with no ending: DuckDB asks for the extension that would fetch it."""
    off = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    with duckdb.connect(config=off) as db, pytest.raises(duckdb.Error, match="extension"):
        db.execute(f'SELECT * FROM "{scheme}://example/plans"')
    assert names_a_file(f"{scheme}://example/plans", "duckdb")


@pytest.mark.parametrize(
    "address", ["https://example.invalid/data", "http://example.invalid", "s3://bucket/data/2026"]
)
def test_an_address_with_no_ending_stops_the_package(built, address):
    with pytest.raises(PackageInvalid) as refused:
        built(address)
    assert "an address" in str(refused.value)


@pytest.fixture
def built(duckdb_built, tmp_path):
    def build(table):
        tables = {"orders": ([("state", "text")], [("CA",), ("NY",)])}
        models = {"orders": MODEL.format(table=table)}
        return duckdb_built(tmp_path, graph="entities: {}\n", models=models, tables=tables)

    return build


def test_a_file_beside_the_process_is_not_read(built, tmp_path, monkeypatch):
    (tmp_path / "notes.json").write_text('{"state": "from a file"}')
    monkeypatch.chdir(tmp_path)
    with pytest.raises(PackageInvalid):
        built("notes.json")


def test_a_view_that_reads_a_file_is_read(built, tmp_path):
    (tmp_path / "notes.csv").write_text("state\nfrom a file\n")
    shop = built("notes")
    with duckdb.connect(shop.connection["path"]) as db:
        db.execute(f"CREATE VIEW shop.notes AS FROM read_csv('{tmp_path / 'notes.csv'}')")
    reply = query(shop.package, {"metrics": ["rows"], "by": ["state"]}, connection=shop.connection)
    assert reply.rows == [["from a file", 1]], reply.warehouse_error
