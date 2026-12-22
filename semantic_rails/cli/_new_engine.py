"""The commands of `semantic-rails`, written on the public boundary only.

Implements `query`, `catalog`, `values`, `check`, `export`, `export-contract` and
`mcp stdio`, with `--verbose` and `--sql` on `query`, which change the text only, and a dry run
that prints its SQL, which `render_text` decides. Every engine name comes from `semantic_rails`
itself; `mcp stdio` starts the Query MCP of `semantic_rails/query_mcp`.

What every command shares:

- The package is `--path`, else the package folder the command is run in (`_locate`). The command
  line passes no `connection` argument and no caller view.
- Output is `render_text(result)`; `--json` prints the typed result, its `model_dump(mode="json")`.
  `export-contract` always prints its JSON.
- Exit codes: 0 for a `defined` or `composed` query and for a check report
  with no `fail`; 2 when the warehouse is needed and cannot be reached: no connection was found
  (a `failed` query or `values` whose package writes no `connection:` map), or it could not be
  opened (`warehouse_error.kind` `connection_failed` on `query` and `values`; `live.reason`
  `"connection_failed"` on `check`); 1 for everything else, a package that does not load and a
  command written wrongly included.
- A failure is never a traceback. A package that does not load prints its check report (the value
  `PackageInvalid` carries); an argument the engine refuses prints `ArgumentInvalid`'s findings,
  which name the argument and never a value; an error of the engine's own is one line on stderr
  naming no table and no value.
- `semantic-rails --version` prints the program's name and the engine's version.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn

from semantic_rails import (
    ArgumentInvalid,
    Catalog,
    CheckReport,
    PackageInvalid,
    QueryResult,
    Values,
    __version__,
    catalog,
    check_package,
    export,
    export_contract,
    load_package,
    query,
    render_text,
    values,
)

from ._locate import chosen_folder, names_connection, working_folder

__all__ = ["run"]

PROGRAM = "semantic-rails"
NO_PACKAGE = "no package: pass --path <folder>, or run the command in a package folder"
NO_WORKING_FOLDER = "the folder this command runs in cannot be read: pass --path <folder>"
EMPTY_PATH = "--path is empty: it names no package folder"
ANSWERED = frozenset({"defined", "composed"})
PATH_SHOWN = 200  # no message prints more than 200 characters of a path


# ---------------------------------------------------------------- the commands


def run(argv: Sequence[str]) -> int:
    """Run one 0.4.0 command and return its exit code."""
    args = _parser().parse_args(list(argv))
    try:
        result: int = args.handler(args)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # the reader stopped reading (`| head`): nothing more to say
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except PackageInvalid as invalid:
        _emit(invalid.report, args)
        return 1
    except ArgumentInvalid as refused:
        _refused_argument(refused, args)
        return 1
    except Exception as fault:  # the engine's own error: never a traceback, never its text
        _stderr(
            f"the engine stopped on an error of its own ({type(fault).__name__}); "
            "nothing was answered"
        )
        return 1
    return result


def _query(args: argparse.Namespace) -> int:
    folder = _folder(args)
    call: Any = _call_text(args.query_json)  # JSON text: a key sent twice is refused
    result = query(
        load_package(folder),
        call,
        dry_run=args.dry_run,
        timeout_s=args.timeout_s,
        query_tag=args.query_tag,
    )
    _emit(result, args, sql=args.sql, verbose=args.verbose)
    if result.verdict in ANSWERED:
        return 0
    return _failed_exit(result.verdict == "failed", result.warehouse_error, folder)


def _catalog(args: argparse.Namespace) -> int:
    folder = _folder(args)
    found = catalog(load_package(folder), search=args.search, kind=args.kind, name=args.name)
    _emit(found, args)
    return 0 if found.refusal is None else 1


def _values(args: argparse.Namespace) -> int:
    folder = _folder(args)
    page = values(
        load_package(folder),
        args.name,
        search=args.search,
        limit=args.limit,
        offset=args.offset,
    )
    _emit(page, args)
    if page.refusal is None and page.warehouse_error is None:
        return 0
    return _failed_exit(page.warehouse_error is not None, page.warehouse_error, folder)


def _check(args: argparse.Namespace) -> int:
    folder = _folder(args)
    if args.recheck and (args.cache_dir is None or args.snapshot_id is None):
        _stderr("--recheck requires both --cache-dir and --snapshot-id")
        return 1
    if args.cache_dir is not None and args.snapshot_id is None:
        _stderr("--cache-dir requires --snapshot-id")
        return 1
    options: dict[str, Any] = {
        "cache_dir": args.cache_dir,
        "recheck": args.recheck,
        "live": not args.static,
        "suggest_links": args.suggest_links,
        "against": args.against,
        "calls": [_call_text(value, "--call") for value in args.call] or None,
        "snapshot_id": args.snapshot_id,
    }
    if args.only:
        only = [name for given in args.only for name in _names(given)]
        if not only:
            _stderr("--only names no check: write check names, comma separated")
            raise SystemExit(1)
        options["only"] = only
    if args.model:
        options["models"] = list(args.model)
    if args.timeout is not None:
        options["timeout_s"] = args.timeout
    if args.max_rows is not None:
        options["max_rows"] = args.max_rows
    report = check_package(folder, full=args.full, counts_only=args.counts_only, **options)
    _emit(report, args)
    return _check_exit(report)


def _export(args: argparse.Namespace) -> int:
    report = export(
        load_package(_folder(args)),
        _call_text(args.query_json),
        Path(args.out).expanduser(),
        format=args.format,
        max_rows=args.max_rows,
        timeout_s=args.timeout,
    )
    if args.json:
        print(report.model_dump_json(indent=2))
    elif report.path is None:
        print(f"{report.verdict}: {report.message}")
        for error in report.errors:
            print(f"{error.at}: {error.problem} Fix: {error.fix}")
    else:
        print(
            f"{report.path} ({report.format}), {report.rows} rows, {report.bytes} bytes\n"
            f"SHA-256 {report.sha256}\nRevision {report.package_revision}"
        )
    return 0 if report.verdict in ANSWERED else 1


def _export_contract(args: argparse.Namespace) -> int:
    folder = _folder(args)
    contract = export_contract(folder, format="metrics" if args.format == "metrics" else "contract")
    # What `export-contract` prints: the document's JSON, keys sorted, indented two spaces.
    text = json.dumps(contract.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    if args.output:
        try:
            output = Path(args.output).expanduser()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
        except (OSError, RuntimeError, ValueError):
            _stderr(f"cannot write {_shown(args.output)}; nothing was written")
            return 1
    else:
        sys.stdout.write(text)
    return 0


def _mcp_stdio(args: argparse.Namespace) -> int:
    from semantic_rails.query_mcp import main as serve_query

    folder = _folder(args)
    argv = ["--path", str(folder)]
    if args.typed:
        argv.append("--typed")
    if args.timeout_s is not None:
        argv += ["--timeout-s", args.timeout_s]
    if args.query_tag is not None:
        argv += ["--query-tag", args.query_tag]
    if args.export_dir is not None:
        argv += ["--export-dir", args.export_dir]
    try:
        serve_query(argv)
    except SystemExit as stop:
        # The server stops at start on a flag that breaks its rule, with argparse's code 2; on the
        # command line 2 means the warehouse could not be reached, so it is 1.
        if stop.code is None or stop.code == 0:
            return 0
        return 1 if stop.code == 2 or not isinstance(stop.code, int) else stop.code
    return 0


# ---------------------------------------------------------------- exit codes


def _failed_exit(failed: bool, error: Any, folder: Path) -> int:
    """2 when a warehouse was needed and could not be reached, else 1: the connection could not
    be opened (`warehouse_error.kind` `connection_failed`), or no connection was found. The
    command line passes no `connection` argument, so a package that writes no `connection:` map
    has none; a timeout, or a statement the warehouse
    refused, is 1."""
    if not failed or error is None:
        return 1
    if error.kind == "connection_failed":
        return 2
    if error.kind == "warehouse_error":
        return 1 if names_connection(folder) else 2
    return 1


def _check_exit(report: CheckReport) -> int:
    if report.live.reason == "connection_failed":
        return 2
    package_error = report.live.reason == "package_error" or any(
        finding.severity == "error" for finding in report.static.findings
    )
    tests_failed = report.tests is not None and (
        report.tests.summary.fail > 0 or report.tests.summary.failed > 0
    )
    patch = getattr(report.compare, "patch", None)
    regressions = patch and (patch.remaining or patch.repaired)
    return 1 if package_error or report.summary.fail > 0 or tests_failed or regressions else 0


# ---------------------------------------------------------------- output


def _emit(
    result: QueryResult | Catalog | Values | CheckReport,
    args: argparse.Namespace,
    *,
    sql: bool = False,
    verbose: bool = False,
) -> None:
    """`--json` prints the typed result; otherwise its text, where `--sql` and `--verbose` add
    sections to a query result's and change nothing else."""
    if getattr(args, "json", False):
        text = json.dumps(result.model_dump(mode="json"), indent=2)
    elif isinstance(result, QueryResult):
        text = render_text(result, include=["sql"] if sql else [], verbose=verbose)
    else:
        text = render_text(result)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _refused_argument(refused: ArgumentInvalid, args: argparse.Namespace) -> None:
    findings = [finding.model_dump(mode="json") for finding in refused.findings]
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps({"findings": findings}, indent=2) + "\n")
        return
    for finding in refused.findings:
        sys.stdout.write(f"{finding.code}: {finding.problem}\n  Fix: {finding.fix}\n")


def _stderr(message: str) -> None:
    sys.stderr.write(f"{PROGRAM}: {message}\n")


# ---------------------------------------------------------------- reading the command line


def _folder(args: argparse.Namespace) -> Path:
    if args.path is not None and not args.path.strip():
        _stderr(EMPTY_PATH)  # never read as the working folder
        raise SystemExit(1)
    folder = chosen_folder(args.path)
    if folder is None:
        _stderr(NO_PACKAGE if args.path or working_folder() is not None else NO_WORKING_FOLDER)
        raise SystemExit(1)
    return folder


def _shown(path: str) -> str:
    """A path as a message prints it: at most PATH_SHOWN characters."""
    return path if len(path) <= PATH_SHOWN else path[: PATH_SHOWN - 3] + "..."


def _call_text(given: str, option: str = "--query-json") -> str:
    """`--query-json`: the call as JSON text, or `@file` for a file that holds it."""
    if not given.startswith("@"):
        return given
    try:
        return Path(given[1:]).expanduser().read_text(encoding="utf-8")
    except (OSError, RuntimeError, ValueError):  # UnicodeDecodeError is a ValueError
        _stderr(f"{option}: cannot read the file {_shown(given[1:])} as UTF-8 text")
        raise SystemExit(1) from None


def _names(given: str) -> list[str]:
    return [name.strip() for name in given.split(",") if name.strip()]


class _Parser(argparse.ArgumentParser):
    """argparse, with a command written wrongly exiting 1: exit code 2 means the warehouse could
    not be reached."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        _stderr(message)
        raise SystemExit(1)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROGRAM, description="Semantic Rails 0.4.0 commands.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def command(name: str, handler: Callable[[argparse.Namespace], int], about: str) -> Any:
        sub = commands.add_parser(name, description=about, help=about)
        sub.add_argument("--path", default=None, help="the package folder")
        sub.set_defaults(handler=handler)
        return sub

    def json_flag(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--json", action="store_true", help="print the typed result as JSON")

    q = command("query", _query, "Ask the package one call.")
    q.add_argument("--query-json", required=True, help="the call as JSON, or @file")
    q.add_argument("--dry-run", action="store_true", help="build the SQL, run nothing")
    q.add_argument("--timeout-s", type=float, default=None, help="bound the call's warehouse time")
    q.add_argument("--query-tag", default=None, help="tag the call's warehouse statements")
    q.add_argument("--verbose", action="store_true", help="print every section of the text")
    q.add_argument(
        "--sql",
        action="store_true",
        help="add the SQL to the text, each check's beside the answer's",
    )
    json_flag(q)

    c = command("catalog", _catalog, "List the names a call may use.")
    c.add_argument("name", nargs="?", default=None, help="one name")
    c.add_argument("--search", default=None, help="a word to look for")
    c.add_argument("--kind", default=None, help="one kind of name")
    json_flag(c)

    v = command("values", _values, "List the values of one attribute from the warehouse.")
    v.add_argument("name", help="the attribute as a call writes it, such as account.plan")
    v.add_argument("--search", default=None, help="a word to look for")
    v.add_argument("--limit", type=int, default=50, help="values on the page (default 50)")
    v.add_argument("--offset", type=int, default=0, help="values to skip (default 0)")
    json_flag(v)

    k = command("check", _check, "Check the package's files, then its claims on live rows.")
    links = dict(nargs="?", type=int, const=True, default=False, metavar="PAIRS")
    k.add_argument("--suggest-links", **links, help="check advisory keys, on PAIRS pairs (256)")
    k.add_argument("--against", help="baseline package folder to compare")
    k.add_argument(
        "--call", action="append", default=[], help="concrete call as JSON or @file (repeatable)"
    )
    k.add_argument("--snapshot-id", help="immutable data snapshot or load epoch for live evidence")
    k.add_argument("--static", action="store_true", help="the load findings only, no warehouse")
    k.add_argument(
        "--recheck", action="store_true", help="refresh checks with --cache-dir and --snapshot-id"
    )
    k.add_argument("--cache-dir", help="reuse verified keys and links with --snapshot-id")
    k.add_argument("--only", action="append", default=[], help="check names, comma separated")
    k.add_argument("--model", action="append", default=[], help="one model (repeatable)")
    k.add_argument("--full", action="store_true", help="read whole tables above --max-rows")
    k.add_argument("--counts-only", action="store_true", help="counts only, no values")
    k.add_argument("--timeout", type=float, default=None, help="seconds per check item (30)")
    k.add_argument("--max-rows", type=int, default=None, help="rows read before sampling")
    json_flag(k)

    dataset = commands.add_parser("export", help="Write a governed dataset to a file.")
    dataset.add_argument("path", metavar="folder", help="the package folder")
    dataset.add_argument("--query-json", required=True, help="the call as JSON, or @file")
    dataset.add_argument("--out", required=True, help="output file")
    dataset.add_argument("--format", choices=("csv", "parquet"), help="defaults to the file suffix")
    dataset.add_argument("--max-rows", type=int, help="maximum exported rows")
    dataset.add_argument("--timeout", type=float, help="bound the export time in seconds")
    dataset.set_defaults(handler=_export)
    json_flag(dataset)

    e = command("export-contract", _export_contract, "Print the dbt and SQLMesh contract.")
    e.add_argument("--format", choices=("validation", "metrics"), default="validation")
    e.add_argument("--output", "-o", default="", help="write the JSON to this file")
    json_flag(e)

    mcp = commands.add_parser("mcp", help="Serve the Query MCP over stdio.")
    servers = mcp.add_subparsers(dest="server", required=True, parser_class=_Parser)
    stdio = servers.add_parser("stdio", description="Serve the Query MCP over stdio.")
    stdio.add_argument("--path", default=None, help="the package folder")
    stdio.add_argument("--typed", action="store_true", help="send the typed result too")
    stdio.add_argument(
        "--timeout-s",
        default=None,
        help="warehouse call timeout in seconds (default 30, 0 disables)",
    )
    stdio.add_argument("--query-tag", default=None, help="tag each query's warehouse statements")
    stdio.add_argument("--export-dir", help="enable dataset export inside this directory")
    stdio.set_defaults(handler=_mcp_stdio)
    return parser
