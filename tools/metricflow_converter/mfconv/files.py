"""Writes the converter's files into a folder without touching anything it did not write itself.

`converted.json` in that folder holds the converter's name and the SHA-256 of every file of the last run.
A new run replaces or removes a file only when that record is the converter's own, names no path but those
the converter writes, and the file still has those bytes. Anything else in the way (another tool's record,
a file written by hand, one edited since, a link) stops the run before the first byte is written.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

RECORD = "converted.json"
WRITER = "tools/metricflow_converter/convert.py"
OUTPUTS = re.compile(
    r"report\.md|report\.json|saved_queries\.yml|calls\.yml"
    r"|package/(package|graph|metrics/metrics|models/[a-z][a-z0-9_]*)\.yml"
)


class NotOurs(Exception):
    """What is in the way, and what to do."""


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _record(out: Path) -> dict[str, str]:
    """The files of the last run, or none when any part of the record is not the converter's."""
    path = out / RECORD
    if path.is_symlink() or not path.exists():
        return {}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        files = {str(k): str(v) for k, v in record["files"].items()}
        ours = record["written_by"] == WRITER and all(OUTPUTS.fullmatch(name) for name in files)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
    return files if ours else {}


def write_all(out: Path, files: dict[str, str]) -> None:
    for relative in files:
        if not OUTPUTS.fullmatch(relative):
            raise NotOurs(f"{relative!r} is no path the converter writes")
    before = _record(out)
    held = (
        {p.relative_to(out).as_posix(): p for p in sorted((out / "package").rglob("*"))}
        if (out / "package").exists()
        else {}
    )
    held |= {
        name: out / name
        for name in (*files, *before, RECORD)
        if (out / name).is_symlink() or (out / name).exists()
    }
    foreign = []
    for name in ("", "package"):
        if (out / name).is_symlink():
            foreign.append(f"{name or '.'} (a link)")
    for relative, path in sorted(held.items()):
        if path.is_symlink():
            foreign.append(f"{relative} (a link)")
        elif path.is_dir():
            if relative in files:
                foreign.append(f"{relative} (a folder)")
        elif relative == RECORD:
            if not before:
                foreign.append(f"{relative} (not written by this converter)")
        elif relative not in before:
            foreign.append(f"{relative} (not written by this converter)")
        elif _hash(path.read_bytes()) != before[relative]:
            foreign.append(f"{relative} (changed since the converter wrote it)")
    if foreign:
        shown = "\n  ".join(foreign[:20]) + (
            f"\n  and {len(foreign) - 20} more" if len(foreign) > 20 else ""
        )
        raise NotOurs(
            f"{out} holds files that are not the converter's to replace. Give --out a new folder, or move these away:\n  {shown}"
        )
    root = out.resolve()
    for relative in (*files, *before):  # the last word on where a byte goes
        if not (out / relative).resolve().is_relative_to(root):
            raise NotOurs(f"{relative!r} leads out of the output folder")
    for relative in sorted(set(before) - set(files)):
        (out / relative).unlink(missing_ok=True)
    for relative, text in files.items():
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    record = {
        "written_by": WRITER,
        "files": {k: _hash(v.encode("utf-8")) for k, v in sorted(files.items())},
    }
    (out / RECORD).write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
