"""Which package folder a command reads.

A command that uses a package takes `--path <folder>`, else the package folder it is run in (the
nearest folder from the working folder upward that holds a `package.yml`). A folder that does not
load is `PackageInvalid` with its report: a half-written `package.yml`, a folder with none, a path
that does not exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

__all__ = [
    "chosen_folder",
    "names_connection",
]

PACKAGE_FILE = "package.yml"


def working_folder() -> Path | None:
    """The folder the command is run in, or None when the system cannot give it (it was deleted,
    or may not be read)."""
    try:
        return Path.cwd().resolve()
    except (OSError, RuntimeError):
        return None


def chosen_folder(path: str | None) -> Path | None:
    """The package folder a command reads: `--path` as given, else the nearest folder from the
    working folder upward that holds a `package.yml`. None when neither names one. Never raises:
    a path the system cannot expand or resolve is kept as written, for the engine to judge."""
    if path:
        return _as_written(path)
    here = working_folder()
    if here is not None:
        for folder in (here, *here.parents):
            if _is_file(folder / PACKAGE_FILE):
                return folder
    return None


def names_connection(folder: Path) -> bool:
    """Whether the package's `package.yml` writes a `connection:` map. The command line passes no
    `connection` argument, so without that map no connection is found."""
    data = _mapping_in(folder / PACKAGE_FILE, package_file=True)
    return data is not None and bool(data.get("connection"))


def _as_written(path: str) -> Path:
    written = Path(path)
    try:
        return written.expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return written


def _is_file(file: Path) -> bool:
    try:
        return file.is_file()
    except (OSError, ValueError):
        return False


def _mapping_in(file: Path, *, package_file: bool = False) -> dict[str, Any] | None:
    try:
        text = file.read_text(encoding="utf-8")
        data = package_yaml(text) if package_file else yaml.safe_load(text)
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def package_yaml(text: str) -> Any:
    """A package file's YAML as the engine reads it: a text with
    an anchor, an alias or a merge key (`&name`, `*name`, a plain `<<` key or `!!merge`), found on its tokens
    before anything is expanded, does not read (`yaml.YAMLError`). The surfaces may not import
    the engine's reader, so the command line and the Architect share this
    one, which decides as `findings.read_yaml_text` does."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    key_next = False
    handles = dict(_TAG_HANDLES)
    for token in yaml.scan(text, Loader=loader):
        if isinstance(token, yaml.DirectiveToken) and token.name == "TAG":
            handles[token.value[0]] = token.value[1]
        if isinstance(token, (yaml.AnchorToken, yaml.AliasToken)) or (
            key_next and _merge_key(token, handles)
        ):
            raise yaml.YAMLError("a package file takes no anchor, alias or merge key")
        key_next = isinstance(token, yaml.KeyToken)
    return yaml.load(text, Loader=loader)


# YAML's two tag handles before any %TAG directive, and the merge key's tag (YAML 1.1).
_TAG_HANDLES = {"!": "!", "!!": "tag:yaml.org,2002:"}
_MERGE_TAG = "tag:yaml.org,2002:merge"


def _merge_key(token: object, handles: dict[str, str]) -> bool:
    """Whether a token that opens a mapping key makes it a merge key: a plain `<<`, or the merge
    tag however it is spelled (`!!merge`, `!<tag:yaml.org,2002:merge>`, a %TAG handle)."""
    if isinstance(token, yaml.ScalarToken):
        return bool(token.plain) and token.value == "<<"
    if isinstance(token, yaml.TagToken):
        handle, suffix = token.value
        return (suffix if handle is None else handles.get(handle, handle) + suffix) == _MERGE_TAG
    return False
