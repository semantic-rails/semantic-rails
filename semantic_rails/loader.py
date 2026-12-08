"""semantic_rails.loader: the loader's two entry functions, the cross-file rules and the census.

Implements the four steps of a load (the reader, structure, grammar and one-file rules,
cross-file rules), the key lines, links and routes checked against the models, and the census,
which counts the plain ways with `routing.plain_ways`.

Steps R, S and G run in `findings.read_yaml_text` and the file models of `package_files.py`;
everything that needs more than one file is hand-written here, after every file has parsed. A
file that fails steps R to G is left out of the cross-file rules, and so is what reads it, so one
fault is not reported again as a fault of what depends on it.
"""

from __future__ import annotations

from semantic_rails._loader.files import (
    UnreadableText,
    folder_name,
    package_root,
    read_package,
    read_package_file,
    read_package_folder,
    read_package_yaml,
    readable_folder,
    shown_path,
    static_identity,
)
from semantic_rails._loader.load import (
    load_package_texts,
)
from semantic_rails._loader.read import (
    translate,
)
from semantic_rails._loader.routes import (
    route_line,
    route_ways,
)

__all__ = [
    "UnreadableText",
    "folder_name",
    "load_package_texts",
    "package_root",
    "read_package",
    "read_package_file",
    "read_package_folder",
    "read_package_yaml",
    "readable_folder",
    "route_line",
    "route_ways",
    "shown_path",
    "static_identity",
    "translate",
]
