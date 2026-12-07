"""The package files the Architect reads and writes, inside the operator's workspace root.

`--workspace-root` is the folder the server may write packages in, so every path an agent sends
is resolved inside it and refused outside it; `write_files` writes, replaces or deletes package
files in one transaction (all or none); `project_status` lists the files and reads the
`description:` of each model and link, which are for the author and are not in the catalog. The
file kinds are the four a band 1 package holds; `tests/` files are band 2 and are not written.
`read` returns package files only.
A dbt project named by `create_project(from_dbt=...)` is read inside the workspace too, as 0.3.8
read it.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from semantic_rails.cli._locate import package_yaml
from semantic_rails.query_mcp._serve import safe_text

# The four kinds of file a band 1 package holds.
_PACKAGE_FILE = re.compile(r"package\.yml|graph\.yml|(models|metrics)/[A-Za-z0-9_\-]+\.yml")
_BAND_2 = re.compile(r"tests/.*")
_KINDS = "package.yml, graph.yml, models/<name>.yml or metrics/<name>.yml"
_DESCRIPTION = 300  # the most characters of one description project_status shows


class PathRefused(ValueError):
    """A path outside the workspace, or not one of a package's files; the message says which."""


class WriteFailed(PathRefused):
    """A file the system would not write; everything already written was put back."""


def _shown(path: str) -> str:
    flat = " ".join(path.split())
    return flat if len(flat) <= 60 else flat[:57] + "..."


def inside(workspace: Path, path: str, what: str) -> Path:
    """A path the agent names, relative to the workspace root unless absolute, refused outside
    the workspace."""
    try:
        target = (workspace / path).resolve()
    except (OSError, ValueError):
        raise PathRefused(f"{what} is not a path this system can read.") from None
    if target != workspace and workspace not in target.parents:
        raise PathRefused(f"{what} is outside the workspace; name a path inside it.")
    return target


def project_folder(
    workspace: Path, project: str, *, must_exist: bool = True, new: bool = False
) -> Path:
    """The package folder `project` names, relative to the workspace root ("." is the root). A
    new package (`new`) is not put in a hidden folder."""
    if not project.strip():
        raise PathRefused("project is empty; name the package folder relative to the workspace.")
    if new and any(part.startswith(".") and part != "." for part in Path(project).parts):
        raise PathRefused(f"project {_shown(project)} is a hidden folder; name a plain folder.")
    folder = inside(workspace, project, f"project {_shown(project)}")
    try:
        found = (folder / "package.yml").is_file()
    except OSError:
        raise PathRefused(
            f"project {_shown(project)} is not a folder name this system takes."
        ) from None
    if must_exist and not found:
        raise PathRefused(
            f"project {_shown(project)} has no package.yml; create it with create_project, or "
            "name the package folder relative to the workspace."
        )
    return folder


def holds_package_files(folder: Path) -> bool:
    """Whether a folder already holds any package file, so a new package would replace one."""
    return any(
        (folder / name).exists() for name in ("package.yml", "graph.yml", "models", "metrics")
    )


def package_path(path: str) -> str:
    """A package file's path as written, checked against the kinds of file a package holds."""
    clean = path.strip().replace("\\", "/")
    if clean.startswith("./"):
        clean = clean[2:]
    if _BAND_2.fullmatch(clean):
        raise PathRefused(f"{_shown(path)}: package tests are not written in this version.")
    if not _PACKAGE_FILE.fullmatch(clean):
        raise PathRefused(f"{_shown(path)} is not a package file; write {_KINDS}.")
    return clean


@dataclass(frozen=True)
class Written:
    """What one `write_files` call did."""

    written: int
    deleted: int


def write_transaction(folder: Path, files: list[dict[str, str]], delete: list[str]) -> Written:
    """Write, replace and delete package files all together, or none of them.

    Each new text goes to a temporary file of this call's own beside its target first; then every
    target is replaced and every deletion made. If any step fails, the files touched so far get
    back what they held, and the refusal names the file that could not be written.
    """
    paths = [package_path(entry["path"]) for entry in files]
    removes = [package_path(path) for path in delete]
    _once([*paths, *removes])
    writes = dict(zip(paths, (entry["text"] for entry in files), strict=True))
    for path in [*writes, *removes]:
        if folder not in (folder / path).resolve().parents:
            raise PathRefused(f"{path} leads outside the package folder.")
    if "package.yml" in removes:
        raise PathRefused("package.yml cannot be deleted: a package folder always holds one.")
    missing = [path for path in removes if not (folder / path).is_file()]
    if missing:
        raise PathRefused(f"{', '.join(missing)} is not in the package, so it cannot be deleted.")
    before: dict[str, bytes | None] = {}
    for path in [*writes, *removes]:
        target = folder / path
        before[path] = target.read_bytes() if target.is_file() else None
    call = uuid.uuid4().hex
    staged: dict[str, Path] = {}
    step = ""
    try:
        for path, text in writes.items():
            step = path
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            staged[path] = target.with_name(f".{target.name}.{call}.tmp")
            staged[path].write_text(text, encoding="utf-8")
        for path in writes:
            step = path
            os.replace(staged[path], folder / path)
        for path in removes:
            step = path
            (folder / path).unlink()
    except OSError as fault:
        for path, old in before.items():
            target = folder / path
            if old is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(old)
        reason = fault.strerror or "the system refused it"
        raise WriteFailed(f"{step} could not be written ({reason}); nothing was changed.") from None
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
    return Written(written=len(writes), deleted=len(removes))


def _once(paths: list[str]) -> None:
    """Refuse a path sent twice in one call, or two that differ only in letter case, which name
    one file on a system that ignores case."""
    seen: dict[str, str] = {}
    for path in paths:
        other = seen.get(path.casefold())
        if other == path:
            raise PathRefused(f"{path} is sent twice; send it once.")
        if other is not None:
            raise PathRefused(f"{other} and {path} differ only in letter case; send one of them.")
        seen[path.casefold()] = path


def package_files(folder: Path) -> list[str]:
    """Every file of the package folder, relative and sorted, hidden files left out."""
    found: list[str] = []
    for root, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(names):
            if not name.startswith("."):
                found.append(Path(root, name).relative_to(folder).as_posix())
    return sorted(found)


def descriptions(folder: Path) -> list[str]:
    """The `description:` of each model and each link, as `<where>: <text>` lines. A file that
    does not read as YAML is skipped here; its finding is in the check report."""
    lines: list[str] = []
    for path in sorted((folder / "models").glob("*.yml")):
        data = _yaml(path)
        if isinstance(data, dict) and isinstance(data.get("description"), str):
            lines.append(f"models/{path.name}: {_short(data['description'])}")
    graph = _yaml(folder / "graph.yml")
    links = graph.get("links") if isinstance(graph, dict) else None
    if isinstance(links, dict):
        for link, value in links.items():
            if isinstance(value, dict) and isinstance(value.get("description"), str):
                lines.append(f"graph.yml, {_short(str(link))}: {_short(value['description'])}")
    return lines


def _short(text: str) -> str:
    """A description on one line, cut at `_DESCRIPTION` characters."""
    flat = " ".join(safe_text(text).split())
    return flat if len(flat) <= _DESCRIPTION else flat[: _DESCRIPTION - 3] + "..."


def _yaml(path: Path) -> Any:
    """A package file read as the engine reads it: one with an anchor, an alias or a merge key
    does not read, and is skipped like any unreadable file."""
    try:
        return package_yaml(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError, yaml.YAMLError):
        return None


def read_files(folder: Path, paths: list[str]) -> list[tuple[str, str]]:
    """The text of each package file asked for, inside the package folder. Only the kinds of
    file a package holds are read: anything else in the folder (a `.env` beside it) is refused."""
    clean: list[str] = []
    for path in paths:
        name = path.strip().replace("\\", "/").removeprefix("./")
        if not _PACKAGE_FILE.fullmatch(name):
            raise PathRefused(f"{_shown(path)} is not a package file; read {_KINDS}.")
        clean.append(name)
    _once(clean)
    texts: list[tuple[str, str]] = []
    for name in clean:
        target = (folder / name).resolve()
        if folder not in target.parents:
            raise PathRefused(f"{name} is outside the package folder.")
        if not target.is_file():
            raise PathRefused(f"{name} is not a file of the package.")
        try:
            texts.append((name, target.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            raise PathRefused(f"{name} is not UTF-8 text.") from None
    return texts
