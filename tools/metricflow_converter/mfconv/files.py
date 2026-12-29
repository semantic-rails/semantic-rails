"""Writes the converter's files into a folder without touching anything it did not write itself.

`converted.json` in that folder holds the SHA-256 of every file of the last run. A new run replaces or
removes a file only when it still has those bytes. Anything else in the way (a file written by hand, one
edited since, a link) stops the run before the first byte is written.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

RECORD = "converted.json"


class NotOurs(Exception):
    """What is in the way, and what to do."""


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inside(relative: str) -> bool:
    path = PurePosixPath(relative)
    return (
        bool(path.parts)
        and not path.is_absolute()
        and "\\" not in relative
        and "\0" not in relative
        and not {"..", "."} & set(path.parts)
    )


def _record(out: Path) -> dict[str, str]:
    path = out / RECORD
    if path.is_symlink() or not path.exists():
        return {}
    try:
        found = json.loads(path.read_text(encoding="utf-8"))["files"]
        return {str(k): str(v) for k, v in found.items() if _inside(str(k))}
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
        return {}


def write_all(out: Path, files: dict[str, str]) -> None:
    for relative in files:
        if not _inside(relative) or relative == RECORD:
            raise NotOurs(f"{relative!r} is no path inside the output folder")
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
        "written_by": "tools/metricflow_converter/convert.py",
        "files": {k: _hash(v.encode("utf-8")) for k, v in sorted(files.items())},
    }
    (out / RECORD).write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
