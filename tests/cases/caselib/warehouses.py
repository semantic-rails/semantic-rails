"""Where a case's data is on the warehouse the run is on, and the package folder the engine is given.

PostgreSQL and ClickHouse: the rows are loaded there by the suite's loading script, and a small file
outside the suite says where:

    # warehouses.yml, named by SR_CASES_WAREHOUSE_CONFIG
    postgres:
      connection: {host: localhost, port: 5432, user: suite, password_env: CASES_PG_PASSWORD}
      datasets:                       # each dataset loaded there, and what its connection adds
        pigeon: {connection: {database: cases_pigeon}}
        pigeon_orphans: {connection: {database: cases_pigeon_orphans}}
        fx_scalars:
          connection: {database: cases_fx_scalars}
          not_c: {connection: {database: cases_fx_scalars_en_us}}   # its second database
      log_file: /var/log/postgresql/postgresql.log               # optional: for the once-per-warehouse cases
    clickhouse:
      connection: {host: localhost, port: 8123, user: default}
      datasets:
        pigeon: {schema: cases_pigeon}      # schema: where the tables sit there, if not the dataset's own

"not_c" under a PostgreSQL dataset is that dataset loaded a second time, into a database whose
collation is not C. A case with setup.pg_database: not_c is asked there on PostgreSQL, and on the
dataset's ordinary load on DuckDB and ClickHouse. Where the configuration does not list it, the case
is not asked on PostgreSQL at all: it never falls back to the C database, where it could not fail.

"password_env" names an environment variable; the runner reads it and passes the value as "password"
in the connection argument, which may carry a literal secret. No secret is written in the file."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import socket
import subprocess
import tempfile
from typing import Any

from . import bank

PG_WORDS = ("pg_host", "pg_port", "pg_database", "pg_user", "pg_password")
VARIANTS = ("not_c",)  # A dataset's second PostgreSQL database


class WarehouseProblem(Exception):
    """The warehouse configuration cannot serve this case. The case fails with this line."""


class Warehouse:
    def __init__(
        self, name: str, datasets: dict[str, dict], config_path: str | None = None
    ) -> None:
        self.name = name
        self.datasets = datasets
        self.config: dict[str, Any] = {}
        self.config_path = config_path
        if name != "duckdb":
            if not config_path:
                raise WarehouseProblem(
                    f"SR_CASES_WAREHOUSE={name} needs SR_CASES_WAREHOUSE_CONFIG=<file>: the file "
                    "that says where each dataset is loaded."
                )
            doc = bank.read_yaml(pathlib.Path(config_path)) or {}
            if name not in doc:
                raise WarehouseProblem(f"{config_path} has no entry for {name}")
            self.config = doc[name] or {}
        self._tmp = pathlib.Path(tempfile.mkdtemp(prefix="cases-"))
        self._copies: dict[tuple[str, str | None], pathlib.Path] = {}
        self._port: int | None = None

    # ------------------------------------------------------------ what is loaded
    def loaded(self) -> set[str] | None:
        """The datasets loaded on this warehouse; None on DuckDB, where every dataset is its own file."""
        if self.name == "duckdb":
            return None
        listed = self.config.get("datasets") or {}
        names = set(listed.keys())
        for dataset, entry in listed.items():
            for variant in VARIANTS:
                if isinstance(entry, dict) and variant in entry:
                    names.add(f"{dataset}#{variant}")  # The dataset's second database
        return names

    def _dataset(self, dataset: str) -> dict:
        if dataset not in self.datasets:
            raise WarehouseProblem(f"no dataset is named {dataset}")
        return self.datasets[dataset]

    def dataset_path(self, dataset: str) -> pathlib.Path:
        entry = self._dataset(dataset)
        path = entry.get("path")
        if path is None or not pathlib.Path(path).exists():
            raise WarehouseProblem(
                f"dataset {dataset}: its file is not there ({path}). "
                "Frozen data sits beside the suite; set CASES_DATA_ROOT if it is elsewhere."
            )
        return pathlib.Path(path)

    def schema_override(self, dataset: str | None) -> str | None:
        if self.name == "duckdb" or dataset is None:
            return None
        return ((self.config.get("datasets") or {}).get(dataset) or {}).get("schema")

    # ------------------------------------------------------------ the connection argument
    def connection(self, dataset: str, variant: str | None = None) -> dict[str, Any]:
        """The dataset's own connection on this warehouse: what the runner passes as connection=.
        variant: the dataset's second database there (not_c), for a case that asks for it."""
        if self.name == "duckdb":
            return {"path": str(self.dataset_path(dataset))}
        listed = (self.config.get("datasets") or {}).get(dataset)
        if listed is None:
            raise WarehouseProblem(
                f"dataset {dataset} is not listed for {self.name} in {self.config_path}"
            )
        merged = dict(self.config.get("connection") or {})
        merged.update((listed or {}).get("connection") or {})
        if variant:
            other = (listed or {}).get(variant)
            if not isinstance(other, dict) or not other.get("connection"):
                raise WarehouseProblem(
                    f"dataset {dataset} has no {variant} database for {self.name} in {self.config_path}"
                )
            merged.update(other["connection"])
        return self._with_secrets(merged)

    @staticmethod
    def _with_secrets(options: dict[str, Any]) -> dict[str, Any]:
        out = {}
        for key, value in options.items():
            if key.endswith("_env") and isinstance(value, str):
                secret = os.environ.get(value)
                if secret is None:
                    raise WarehouseProblem(
                        f"the environment variable {value} is not set (the warehouse "
                        f"configuration names it under {key})"
                    )
                out[key[:-4]] = secret
            else:
                out[key] = value
        return out

    def words(self, dataset: str | None) -> dict[str, Any]:
        """The values of the {words} a case's connection may hold."""
        words: dict[str, Any] = {"missing_dir": str(self._tmp / "no_such_folder")}
        # Both live in the runner's own temporary folder, so an engine that opened either read-write
        # could create nothing beside a dataset.
        a_folder = self._tmp / "a_folder"
        a_folder.mkdir(exist_ok=True)
        words["existing_dir"] = str(a_folder)
        words["missing_file"] = str(a_folder / "no_such_file.duckdb")
        if dataset is not None and self.name == "duckdb":
            words["dataset_path"] = str(self.dataset_path(dataset))
        words["closed_port"] = self.closed_port()
        if self.name == "postgres" and dataset is not None:
            options = self.connection(dataset)
            for word in PG_WORDS:
                key = word[3:]
                if key in options:
                    words[word] = options[key]
        return words

    def closed_port(self) -> int:
        """A port with nothing listening: one the system just handed out and the runner closed again."""
        if self._port is None:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                self._port = probe.getsockname()[1]
        return self._port

    def fill(self, value: Any, dataset: str | None) -> Any:
        """Fill the {words} in every text value. A value that is one port word alone becomes a number."""
        words = self.words(dataset)

        def one(item: Any) -> Any:
            if isinstance(item, dict):
                return {key: one(inner) for key, inner in item.items()}
            if isinstance(item, list):
                return [one(inner) for inner in item]
            if not isinstance(item, str):
                return item
            whole = re.fullmatch(r"\{([a-z_]+)\}", item)
            if whole and whole.group(1) in words:
                return words[whole.group(1)]

            def swap(match: re.Match) -> str:
                word = match.group(1)
                if word not in words:
                    raise WarehouseProblem(
                        f"the case writes {{{word}}}, which this run cannot fill "
                        f"(warehouse {self.name})"
                    )
                return str(words[word])

            return re.sub(r"\{([a-z_]+)\}", swap, item)

        return one(value)

    # ------------------------------------------------------------ the package folder
    def package_path(self, package: str, dataset: str | None) -> pathlib.Path:
        frozen = bank.PACKAGES / package
        own = bank.package_warehouse(package)
        retarget = self.name != "duckdb" and own == "duckdb"
        schema = self.schema_override(dataset) if retarget else None
        relative = self._relative_data_path(package)
        inside = self._inside_data_file(package)
        if not retarget and relative is None and inside is None:
            return frozen
        key = (package, schema)
        if key not in self._copies:
            root = self._tmp / (self.name + ("-" + schema if schema else "")) / "packages"
            target = root / package
            shutil.copytree(frozen, target)
            if retarget:
                self._rewrite(target / "package.yml", schema)
            if relative is not None:
                self._link_data(root, relative)
            if inside is not None:
                self._copy_data_inside(target, inside)
            self._copies[key] = target
        return self._copies[key]

    def sibling_path(self, package: str, dataset: str | None, sibling: str) -> pathlib.Path:
        """Make sure a second package sits beside the first, where a relative compare_to finds it."""
        first = self.package_path(package, dataset)
        if first.parent == bank.PACKAGES:
            return bank.PACKAGES / sibling
        target = first.parent / sibling
        if not target.exists() and (bank.PACKAGES / sibling).is_dir():
            shutil.copytree(bank.PACKAGES / sibling, target)
            if self.name != "duckdb" and bank.package_warehouse(sibling) == "duckdb":
                self._rewrite(target / "package.yml", self.schema_override(dataset))
        return target

    def _rewrite(self, package_yml: pathlib.Path, schema: str | None) -> None:
        if not package_yml.exists():
            return
        lines = package_yml.read_text(encoding="utf-8").split("\n")
        for index, line in enumerate(lines):
            if re.match(r"^warehouse:\s*\S+", line):
                lines[index] = f"warehouse: {self.name}"
            elif schema and re.match(r"^schema:\s*\S+", line):
                lines[index] = f"schema: {schema}"
        package_yml.write_text("\n".join(lines), encoding="utf-8")

    @staticmethod
    def _relative_data_path(package: str) -> str | None:
        path = (bank.package_connection(package) or {}).get("path")
        if isinstance(path, str) and path.startswith("../_data/"):
            return path
        return None

    @staticmethod
    def _inside_data_file(package: str) -> str | None:
        """The name of a DuckDB file the package's connection: map names inside the package folder
        itself (path: <dataset>.duckdb, no folder in it). That file is no package file."""
        path = (bank.package_connection(package) or {}).get("path")
        if (
            isinstance(path, str)
            and "/" not in path
            and "\\" not in path
            and path.endswith(".duckdb")
        ):
            return path
        return None

    def _copy_data_inside(self, target: pathlib.Path, name: str) -> None:
        """Put the dataset's file into the copy of the package folder, as a real file and not a link,
        under the name the connection: map gives."""
        dataset = pathlib.PurePosixPath(name).stem
        if dataset in self.datasets and not (target / name).exists():
            shutil.copyfile(self.dataset_path(dataset), target / name)

    def _link_data(self, root: pathlib.Path, relative: str) -> None:
        """packages/_data/<dataset>.duckdb -> the dataset's file. A path under a folder that is not a
        dataset's (../_data/no_such_folder/x.duckdb) is left missing: that is what its case tests."""
        data = root / "_data"
        data.mkdir(parents=True, exist_ok=True)
        inner = pathlib.PurePosixPath(relative[len("../_data/") :])
        if len(inner.parts) != 1:
            return
        dataset = inner.stem
        link = data / inner.name
        if dataset in self.datasets and not link.exists():
            link.symlink_to(self.dataset_path(dataset))

    # ------------------------------------------------------------ before and after a run
    def check_command(self) -> str | None:
        """Run the loading script's own fingerprint check for this warehouse. None when it holds."""
        command = self.config.get("check_command")
        if not command:
            return None
        done = subprocess.run(command, cwd=bank.HOME, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            return (
                f"the fingerprint check for {self.name} failed ({' '.join(map(str, command))}):\n"
                + (done.stdout + done.stderr).strip()[-2000:]
            )
        return None

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)
