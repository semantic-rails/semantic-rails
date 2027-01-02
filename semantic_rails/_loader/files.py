"""Package folder access, file reading, and static identity."""

from __future__ import annotations

import errno
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

from semantic_rails.findings import LineMap, YamlText, error, read_yaml_text

# A link to nothing, or to itself: no file, as an editor's lock file is none.
_LEADS_NOWHERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


def read_package_folder(path: str | Path) -> dict[str, str]:
    """Every file of the folder, by its path inside the package with forward slashes, as text.
    A file or folder whose name starts with a dot is the system's or an editor's, not the
    package's, and is not read. A byte that is not UTF-8 is kept as a lone surrogate, which the
    reader refuses as `yaml_unreadable`; nothing is replaced. A file or
    folder the process may not read is an `UnreadableText`, which the loader refuses the same
    way. `FileNotFoundError` when there is no folder at the path: an empty string,
    and a path the system refuses (too long, a null byte), are no folder; its message shows at
    most 200 characters of the path."""
    text = os.fspath(path)
    try:
        found = bool(text) and "\x00" not in text and os.path.isdir(text)
    except (OSError, ValueError):  # a path the system refuses
        found = False
    if not found:
        raise FileNotFoundError(f"no package folder at {shown_path(text)}")
    files: dict[str, str] = {}

    def unreadable(fault: OSError) -> None:
        where = os.path.relpath(fault.filename or text, text)
        # the folder itself: nothing in it, package.yml included, can be read
        files["package.yml" if where == "." else Path(where).as_posix()] = UnreadableText()

    for folder, inner, names in os.walk(text, onerror=unreadable):
        inner[:] = [name for name in inner if not name.startswith(".")]
        for name in names:
            item = Path(folder, name)
            relative = item.relative_to(text).as_posix()
            if name.startswith("."):
                continue
            try:
                if stat.S_ISREG(os.stat(item).st_mode):
                    files[relative] = item.read_text(encoding="utf-8", errors="surrogateescape")
            except OSError as fault:
                if fault.errno not in _LEADS_NOWHERE:
                    files[relative] = UnreadableText()
    return dict(sorted(files.items()))


def read_package(path: str | Path) -> tuple[dict[str, str], str]:
    """The files of a package folder and its root, as the public functions read a path. No
    operating-system error leaves: with no folder at the path there is no
    file, which the loader reads as a package with no package.yml. The root is the resolved
    absolute path."""
    try:
        files = read_package_folder(path)
    except FileNotFoundError:
        files = {}
    return files, package_root(path)


def readable_folder(path: str | Path) -> bool:
    """Whether the path names a folder the process can list: not
    an empty string, a path the system refuses, a missing folder, a file, or a folder whose
    listing is refused."""
    text = os.fspath(path)
    try:
        if not text or "\x00" in text or not os.path.isdir(text):
            return False
        os.listdir(text)
    except (OSError, ValueError):
        return False
    return True


def package_root(path: str | Path) -> str:
    """The resolved absolute path of a package folder, for any path a
    caller may give: one the system refuses is kept as written."""
    text = os.fspath(path)
    try:
        return str(Path(text).resolve()) if text and "\x00" not in text else text
    except (OSError, ValueError, RuntimeError):
        try:
            return os.path.abspath(text)
        except OSError:  # a relative path, with the working folder gone
            return text


def read_package_file(path: str | Path, file: str) -> str | None:
    """One file of a package folder, read as `read_package_folder` reads it; None when there is
    no folder at the path or no such file in it, an `UnreadableText` when the process may not
    read it. No operating-system error leaves."""
    folder = os.fspath(path)
    try:
        if not (folder and "\x00" not in folder and os.path.isdir(folder)):
            return None
        return Path(folder, file).read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return UnreadableText()


def shown_path(path: str) -> str:
    """A path as a message prints it: at most 200 characters, cut in the middle."""
    shown = path.replace("\x00", "\\x00")
    return shown if len(shown) <= 200 else f"{shown[:98]}...{shown[-99:]}"


def folder_name(root: str) -> str:
    """The folder's own name, as a report names a package that did not load: at most 200
    characters of it."""
    return shown_path(_last_part(root))


class UnreadableText(str):
    """The text of a file or folder the process may not read (its permissions): empty, and
    refused by the loader as `yaml_unreadable`."""


def read_package_yaml(text: str, *, file: str) -> YamlText:
    """One package file read by `findings.read_yaml_text`, which refuses a YAML anchor, alias or
    merge key on the file's tokens; a file the process may not read is
    `yaml_unreadable`."""
    if isinstance(text, UnreadableText):
        return _unreadable_file(file)
    return read_yaml_text(text, file=file)


def _unreadable_file(file: str) -> YamlText:
    folder = "." not in file.rsplit("/", 1)[-1]
    what = "folder" if folder else "file"
    finding = error(
        "yaml_unreadable",
        file,
        None,
        f"The {what} cannot be read: the process that runs the engine may not read it.",
        f"let that process read the {what}, or take it out of the package folder",
    )
    return YamlText(file=file, data=None, lines=LineMap({(): 1}), findings=(finding,))


def _last_part(root: str) -> str:
    parts = [p for p in re.split(r"[\\/]", root) if p]
    return parts[-1] if parts else "package"


def static_identity(files: Mapping[str, str]) -> tuple[str | None, str | None]:
    """package: and warehouse: as package.yml writes them, for a check report of a package that did
    not load; None for each that cannot be read."""
    text = files.get("package.yml")
    data = read_package_yaml(text, file="package.yml").data if text is not None else None
    if not isinstance(data, dict):
        return None, None
    name, warehouse = data.get("package"), data.get("warehouse")
    return (
        name if isinstance(name, str) else None,
        warehouse if isinstance(warehouse, str) else None,
    )
