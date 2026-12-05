"""YAML 1.2 compatible safe loader used for every package YAML read.

Wraps PyYAML's ``CSafeLoader`` / ``SafeLoader`` with the YAML 1.2 boolean
resolution rules so package YAML behaves consistently across hosts that
ship different libyaml builds. Exposes :func:`safe_load` —
:mod:`semantic_rails.config`, :mod:`semantic_rails.config_validation`,
and :mod:`semantic_rails.package_tools` all go through it; it also loads named
entries in a package's ``examples/`` and ``tests/`` directories.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import IO, Any

import yaml

from .errors import SemanticLayerError

_BaseSafeLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_alias_check_root: ContextVar[Path | None] = ContextVar("yaml_alias_check_root", default=None)


class Yaml12SafeLoader(_BaseSafeLoader):  # type: ignore[misc,valid-type]  # dynamic base (CSafeLoader if available, else SafeLoader)
    """PyYAML SafeLoader with YAML 1.2 boolean resolution."""


Yaml12SafeLoader.yaml_implicit_resolvers = {
    key: list(value) for key, value in _BaseSafeLoader.yaml_implicit_resolvers.items()
}

for first_char, resolvers in list(Yaml12SafeLoader.yaml_implicit_resolvers.items()):
    Yaml12SafeLoader.yaml_implicit_resolvers[first_char] = [
        (tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:bool"
    ]

Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def first_yaml_alias_line(content: str | bytes) -> int | None:
    """Find the first alias reference without composing YAML or resolving merges."""
    with suppress(yaml.YAMLError):
        for event in yaml.parse(content, Loader=Yaml12SafeLoader):
            if isinstance(event, yaml.AliasEvent):
                return event.start_mark.line + 1
    return None


class YamlAliasError(SemanticLayerError):
    def __init__(self, path: str, line: int) -> None:
        super().__init__(
            "INVALID_CONFIG",
            f"{path} uses YAML aliases. Write the repeated values out.",
            details={"path": path, "line": line},
        )


@contextmanager
def reject_yaml_aliases(root: str | None) -> Iterator[None]:
    """Check the bytes actually loaded if a source changes after upload preflight."""
    if root is None:
        yield
        return
    token = _alias_check_root.set(Path(root))
    try:
        yield
    finally:
        _alias_check_root.reset(token)


def safe_load(stream: str | bytes | IO[str] | IO[bytes], *, path: str | Path = "") -> Any:
    root = _alias_check_root.get()
    if root is not None and path:
        source = Path(path).absolute()
        if source.is_relative_to(root) and source.suffix.lower() in {".yml", ".yaml"}:
            stream = stream if isinstance(stream, (str, bytes)) else stream.read()
            if line := first_yaml_alias_line(stream):
                raise YamlAliasError(source.relative_to(root).as_posix(), line)
    return yaml.load(stream, Loader=Yaml12SafeLoader)


def load_yaml_file(path: str | Path) -> Any:
    with open(path, encoding="utf-8") as handle:
        return safe_load(handle, path=path)


def load_named_entries(
    root: Path, *, plural_key: str, singular_key: str, defaults: tuple[str, ...] = ()
) -> list[tuple[str, dict[str, Any]]]:
    """Each named entry of the files under ``root``; a ``defaults`` key at a file's top level
    applies to that file's entries that do not set it."""
    entries: list[tuple[str, dict[str, Any]]] = []
    if not root.is_dir():
        return entries
    for file_path in sorted([*root.rglob("*.yml"), *root.rglob("*.yaml")]):
        raw = dict(safe_load(file_path.read_text(encoding="utf-8"), path=file_path) or {})
        shared = {key: raw[key] for key in defaults if key in raw}
        mapping = raw.get(plural_key)
        if isinstance(mapping, dict):
            for entry_id, spec in mapping.items():
                entries.append((str(entry_id), {**shared, **dict(spec or {})}))
            continue
        single = raw.get(singular_key)
        if isinstance(single, dict):
            entries.append((str(single.get("id", file_path.stem)), {**shared, **dict(single)}))
    return entries
