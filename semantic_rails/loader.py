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

import difflib as difflib
import hashlib as hashlib
import json as json
import os as os
import re as re
from collections.abc import Iterator as Iterator
from collections.abc import Mapping as Mapping
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from pathlib import Path as Path
from types import MappingProxyType as MappingProxyType
from typing import Any as Any
from typing import get_args as get_args

from pydantic import ValidationError as ValidationError

from semantic_rails._loader.files import UnreadableText as UnreadableText
from semantic_rails._loader.files import _last_part as _last_part
from semantic_rails._loader.files import _unreadable_file as _unreadable_file
from semantic_rails._loader.files import folder_name as folder_name
from semantic_rails._loader.files import package_root as package_root
from semantic_rails._loader.files import read_package as read_package
from semantic_rails._loader.files import read_package_file as read_package_file
from semantic_rails._loader.files import read_package_folder as read_package_folder
from semantic_rails._loader.files import read_package_yaml as read_package_yaml
from semantic_rails._loader.files import readable_folder as readable_folder
from semantic_rails._loader.files import shown_path as shown_path
from semantic_rails._loader.files import static_identity as static_identity
from semantic_rails._loader.formulas import _bare_entities as _bare_entities
from semantic_rails._loader.formulas import _first_loop as _first_loop
from semantic_rails._loader.formulas import _formula_nodes as _formula_nodes
from semantic_rails._loader.formulas import _MetricReads as _MetricReads
from semantic_rails._loader.load import _Load as _Load
from semantic_rails._loader.load import load_package_texts as load_package_texts
from semantic_rails._loader.metrics import _REFUSAL_CODE as _REFUSAL_CODE
from semantic_rails._loader.metrics import _columns_read as _columns_read
from semantic_rails._loader.metrics import _instead as _instead
from semantic_rails._loader.read import _METRICS_FILE as _METRICS_FILE
from semantic_rails._loader.read import _MODEL_FILE as _MODEL_FILE
from semantic_rails._loader.read import _NAME as _NAME
from semantic_rails._loader.read import _ONLY as _ONLY
from semantic_rails._loader.read import _READS_ALSO as _READS_ALSO
from semantic_rails._loader.read import __annotations__ as __annotations__
from semantic_rails._loader.read import _for_entry as _for_entry
from semantic_rails._loader.read import _route_reads as _route_reads
from semantic_rails._loader.read import translate as translate
from semantic_rails._loader.routes import _meet as _meet
from semantic_rails._loader.routes import _plain_unique as _plain_unique
from semantic_rails._loader.routes import _route_text as _route_text
from semantic_rails._loader.routes import route_line as route_line
from semantic_rails._loader.routes import route_ways as route_ways
from semantic_rails._loader.state import _Metric as _Metric
from semantic_rails._loader.state import _Model as _Model
from semantic_rails.findings import Finding as Finding
from semantic_rails.findings import LineMap as LineMap
from semantic_rails.findings import Loc as Loc
from semantic_rails.findings import YamlText as YamlText
from semantic_rails.findings import error as error
from semantic_rails.findings import read_yaml_text as read_yaml_text
from semantic_rails.grammar import RESERVED as RESERVED
from semantic_rails.grammar import Arithmetic as Arithmetic
from semantic_rails.grammar import Conversion as Conversion
from semantic_rails.grammar import ForEntry as ForEntry
from semantic_rails.grammar import GrammarError as GrammarError
from semantic_rails.grammar import KeySpec as KeySpec
from semantic_rails.grammar import LinkKey as LinkKey
from semantic_rails.grammar import MeasureFacts as MeasureFacts
from semantic_rails.grammar import MeasureLine as MeasureLine
from semantic_rails.grammar import MetricLine as MetricLine
from semantic_rails.grammar import NameRef as NameRef
from semantic_rails.grammar import Negative as Negative
from semantic_rails.grammar import Reference as Reference
from semantic_rails.grammar import RouteKey as RouteKey
from semantic_rails.grammar import RouteValue as RouteValue
from semantic_rails.grammar import Share as Share
from semantic_rails.grammar import Statistic as Statistic
from semantic_rails.grammar import TimeFunction as TimeFunction
from semantic_rails.grammar import _FormulaChecks as _FormulaChecks
from semantic_rails.grammar import classify_measure as classify_measure
from semantic_rails.grammar import names_in as names_in
from semantic_rails.grammar import parse as parse
from semantic_rails.grammar import print_tree as print_tree
from semantic_rails.package_files import GraphFile as GraphFile
from semantic_rails.package_files import LinkLong as LinkLong
from semantic_rails.package_files import LoadContext as LoadContext
from semantic_rails.package_files import MeasureLong as MeasureLong
from semantic_rails.package_files import MetricLong as MetricLong
from semantic_rails.package_files import MetricsFile as MetricsFile
from semantic_rails.package_files import ModelFile as ModelFile
from semantic_rails.package_files import PackageFile as PackageFile
from semantic_rails.package_files import connection_issues as connection_issues
from semantic_rails.package_files import is_secret as is_secret
from semantic_rails.package_files import measure_text as measure_text
from semantic_rails.package_files import references_in as references_in
from semantic_rails.package_model import ClockDef as ClockDef
from semantic_rails.package_model import DerivedColumn as DerivedColumn
from semantic_rails.package_model import EntityDef as EntityDef
from semantic_rails.package_model import EntityGraph as EntityGraph
from semantic_rails.package_model import KeyLine as KeyLine
from semantic_rails.package_model import LinkDef as LinkDef
from semantic_rails.package_model import LoadedPackage as LoadedPackage
from semantic_rails.package_model import LoadResult as LoadResult
from semantic_rails.package_model import MeasureDef as MeasureDef
from semantic_rails.package_model import MetricDef as MetricDef
from semantic_rails.package_model import ModelDef as ModelDef
from semantic_rails.package_model import Package as Package
from semantic_rails.package_model import RollupDef as RollupDef
from semantic_rails.package_model import RouteDef as RouteDef
from semantic_rails.package_model import SnapshotDef as SnapshotDef
from semantic_rails.routing import EntityWay as EntityWay
from semantic_rails.routing import plain_ways as plain_ways
from semantic_rails.shapes import Name as Name

__all__ = [
    "UnreadableText",
    "folder_name",
    "load_package_texts",
    "read_package",
    "package_root",
    "read_package_file",
    "read_package_folder",
    "read_package_yaml",
    "readable_folder",
    "shown_path",
    "static_identity",
]

# Keep the module path of the original definitions for introspection and pickling.
for _export in tuple(globals().values()):
    if getattr(_export, "__module__", "").startswith("semantic_rails._loader."):
        _export.__module__ = __name__
del _export
