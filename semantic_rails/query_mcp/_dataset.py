"""Local dataset export within the operator's directory."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from semantic_rails import export
from semantic_rails._connection_deadline import DeadlineExpired, active_deadline

from ._serve import Refused, Repeats, Reply, Tool
from ._tools import CALL_PROPERTIES, Loaded, Operator, repeat_refused


def _target(root: Path, name: str) -> Path:
    try:
        dest = (root / name).resolve()
        if (
            ".." not in Path(name).parts
            and root in dest.parents
            and dest.parent.is_dir()
            and not dest.is_dir()
        ):
            return dest
    except (OSError, RuntimeError, ValueError):
        pass
    raise Refused("Name a file inside the export directory without '..'.", "invalid_path")


def _spare(target: Path, package: Path) -> None:
    """Refuse a file the package would read, one that another program may (a new `.envrc`, or the
    `.wal` of a database), and one that is there and is no export: who calls this tool may
    otherwise only read. A package leaves hidden names out."""
    for folder in target.parents:
        if folder.samefile(package) and not any(
            part.startswith(".") for part in target.relative_to(folder).parts
        ):
            raise Refused("Name a file outside the package folder.", "invalid_path")
    if target.suffix.lower() not in (".csv", ".parquet") and (
        "." in target.name or target.exists()
    ):
        raise Refused("Name a file that ends in .csv or .parquet.", "invalid_path")


def _pin(path: Path, stack: ExitStack) -> tuple[int, Path]:
    """A directory handle and a pathname even a native warehouse writer can reopen safely."""
    if sys.platform not in {"darwin", "linux"}:
        raise ValueError("no pinned-directory paths")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    stat = os.fstat(fd)
    anchor = (
        Path("/.vol", str(stat.st_dev), str(stat.st_ino))
        if sys.platform == "darwin"
        else Path("/proc/self/fd", str(fd))
    )
    if not os.path.samestat(stat, anchor.stat()):
        raise ValueError("the directory has no stable pathname")
    return fd, anchor


def _publish(fd: int, relative: Path, staged: Path) -> None:
    # Look up each canonical parent relative to its open directory. A symlink swapped
    # in while the warehouse was writing cannot redirect the final rename.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        for part in relative.parent.parts:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        if (deadline := active_deadline.get()) is not None:
            deadline.check()
        os.replace(staged, relative.name, dst_dir_fd=fd)


def dataset_tool(loaded: Loaded, operator: Operator, directory: Path, stack: ExitStack) -> Tool:
    root = directory.expanduser().resolve(strict=True)
    root_fd, anchor = _pin(root, stack)

    def run(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=operator.typed)
        if refused is not None:
            return refused
        fmt = arguments.get("format")
        name = arguments.get("path", f"{uuid4().hex}.{fmt or 'parquet'}")
        target = _target(root, name)
        with TemporaryDirectory(prefix=".export-", dir=anchor) as scratch, ExitStack() as opened:
            _, workspace = _pin(Path(scratch), opened)
            staged = workspace / ("dataset" + Path(name).suffix)
            package = loaded.package()
            _spare(target, loaded.root)
            connection = opened.enter_context(operator.connected(package))
            if connection is not None and not isinstance(connection, Mapping):
                raise Refused(
                    "Dataset export requires a streaming connection map.", "invalid_connection"
                )
            report = export(
                package,
                arguments["call"],
                staged,
                format=fmt,
                max_rows=arguments.get("max_rows"),
                connection=connection,
                timeout_s=operator.timeout(connection),
            )
            if report.path is not None:
                try:
                    if not os.path.samestat(root.stat(), os.fstat(root_fd)):
                        raise OSError("export directory changed")
                    if (deadline := active_deadline.get()) is not None:
                        deadline.check()
                    _publish(root_fd, target.relative_to(root), staged)
                except DeadlineExpired:
                    report = report.model_copy(
                        update={
                            "path": None,
                            "verdict": "failed",
                            "message": "The export timed out.",
                        }
                    )
                except OSError:
                    raise Refused(
                        "Cannot publish the file inside the export directory.", "invalid_path"
                    ) from None
            if report.path is None:
                summary = report.model_dump(
                    mode="json", include={"verdict", "reason", "message", "errors", "dry_run"}
                )
                line: str = report.verdict
            else:
                summary = report.model_dump(
                    mode="json", include={"format", "rows", "bytes", "sha256", "columns", "preview"}
                )
                summary.update(path=str(target), revision=report.package_revision)
                line = f"Exported {report.rows} rows."
        return Reply(line, summary) if operator.typed else Reply(json.dumps(summary))

    return Tool(
        "export_dataset",
        "Write a governed dataset to a local file and return its summary.",
        {
            "type": "object",
            "properties": {
                "call": {"type": "object", "properties": CALL_PROPERTIES},
                "path": {"type": "string", "description": "File in the export directory"},
                "format": {"enum": ["csv", "parquet"]},
                "max_rows": {"type": "integer", "minimum": 0},
            },
            "required": ["call"],
            "additionalProperties": False,
        },
        run,
    )
