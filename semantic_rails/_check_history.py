"""Local history of successful, whole-table checks. No results or credentials are stored."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from semantic_rails import __version__
from semantic_rails.db_parts.common import option_or_env

if TYPE_CHECKING:
    from semantic_rails.package_model import LoadedPackage
    from semantic_rails.reports import CheckItem


def _digest(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _source(package: LoadedPackage) -> dict[str, str]:
    """Resolve location and user overrides only. Never read credentials to identify a source."""
    options = {k: str(v) for k, v in (package.connection or {}).items()}
    for name in (
        "host",
        "user",
        "account",
        "region",
        "project",
        "credentials_file",
        "path",
        "catalog_path",
        "data_path",
        "http_path",
        "s3_staging_dir",
    ):
        if f"{name}_env" in options:
            options[name] = option_or_env(options, name)
    if package.warehouse == "duckdb" and options.get("path"):
        options["path"] = str((Path(package.root) / Path(options["path"]).expanduser()).resolve())
    return options


class CheckHistory:
    """Each check supplies a stable claim name and the inputs that affect its truth.

    A normal pass replaces the set, so deleting and later restoring a claim checks it again.
    Explicit selections refresh just their claims. A failed or incomplete measurement removes
    any previous success. A missing, unreadable or outdated file always means measure again.
    """

    def __init__(
        self,
        folder: Path,
        package: LoadedPackage,
        *,
        snapshot_id: str,
        refresh: bool,
        partial: bool,
    ) -> None:
        scope = _digest(str(Path(package.root).resolve()), package.name)
        self.path = folder / f"{scope}.json"
        self.refresh = refresh
        self.environment = _digest(
            1,
            __version__,
            package.warehouse,
            package.schema,
            package.timezone,
            _source(package),
            snapshot_id,
        )
        self.previous: dict[str, str] = {}
        try:
            records = json.loads(self.path.read_bytes())
            if isinstance(records, dict) and all(
                isinstance(k, str) and isinstance(v, str) and len(k) == len(v) == 64
                for k, v in records.items()
            ):
                self.previous = records
        except (OSError, ValueError, RecursionError):
            pass
        self.current = self.previous.copy() if partial else {}

    def forget(self, *identity: object) -> None:
        self.current.pop(_digest(*identity), None)

    def verify(
        self,
        identity: Sequence[object],
        inputs: Sequence[object],
        *,
        measure: Callable[[], CheckItem],
        reuse: Callable[[], CheckItem],
    ) -> CheckItem:
        key = _digest(*identity)
        stamp = _digest(self.environment, *inputs)
        if not self.refresh and self.previous.get(key) == stamp:
            self.current[key] = stamp
            return reuse()
        self.current.pop(key, None)  # a failed refresh cannot leave a previous pass in place
        item = measure()
        if item.status == "ok" and item.read.whole is True and item.read.statements:
            self.current[key] = stamp
        return item

    def save(self) -> None:
        if self.current == self.previous:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.path.parent) as temp:
                path = Path(temp) / "checks.json"
                with path.open("xb") as stream:
                    os.chmod(path, 0o600)
                    stream.write(json.dumps(self.current, sort_keys=True).encode())
                os.replace(path, self.path)
        except OSError:
            # History is an optimization. A read-only CI runner can still run live checks.
            return
