"""Asking the engine: one case, one call through the public function its kind names.

  query     load_package, then query
  load      load_package (expecting PackageInvalid, or a load with the findings listed)
  check     check_package
  catalog   load_package, then catalog
  values    load_package, then values
  contract  export_contract
  profile   profile

The connection is passed when the call runs, never on load: the dataset's own connection on the
warehouse of the run, as connection=, to query, values, check_package, profile and export_contract.
A case may say otherwise: "none" passes no connection, a map is passed as written once its {words}
are filled in, and {$executor: {...}} passes an executor over the dataset's DuckDB file in place of
a map (executor.py).

One loaded Package per package folder is shared by every case that uses it.

What comes back is kept as an Outcome: the object, its JSON form (model_dump(mode="json")), the
exception if one was raised, and the runner's clock before and after. Every test of a case reads
the one Outcome, so the engine is asked once per case."""

from __future__ import annotations

import copy
import datetime as dt
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import bank, executor
from .engine import Engine, EngineMissing, dump
from .warehouses import Warehouse, WarehouseProblem

UNSET = object()
FUNCTION = {
    "query": "query",
    "load": "load_package",
    "check": "check_package",
    "catalog": "catalog",
    "values": "values",
    "contract": "export_contract",
    "profile": "profile",
}


TOO_LONG_PART = "p" * 300  # The last part of a path the system refuses
LOAD_SECONDS = 10.0  # The runner's bound on one load_package call


class LoadTimeout(Exception):
    """load_package gave no reply within LOAD_SECONDS."""


@dataclass
class Outcome:
    case_id: str
    variant: str  # "run", "dry_run" (the runner's twin) or "renamed"
    kind: str
    function: str  # the public function asked
    package_path: str = ""
    arguments: dict[str, Any] = field(
        default_factory=dict
    )  # what was passed, for the report; no secret
    result: Any = None  # the object the function returned
    reply: Any = None  # its JSON form
    raised: BaseException | None = None  # what the function raised
    raised_in: str = ""  # the function that raised it
    blocked: str | None = None  # the runner could not make the call; the case fails with this
    findings: list[dict] | None = None  # load: the findings; ArgumentInvalid: its findings
    text: str | None = None  # render_text(result), the default text, when a check reads it
    text_error: str | None = None
    texts: dict[tuple, str] = field(
        default_factory=dict
    )  # the text asked with include= or verbose=
    text_errors: dict[tuple, str] = field(default_factory=dict)
    executor: Any = None  # the executor passed as connection=, with what it was sent
    before: dt.datetime | None = None
    after: dt.datetime | None = None
    seconds: float = 0.0
    others: list[Any] = field(default_factory=list)  # setup.threads: the other replies
    log_problems: list[str] = field(
        default_factory=list
    )  # setup.warehouse_log: what the warehouse's log shows
    setup_problems: list[str] = field(
        default_factory=list
    )  # setup.load_path: what the loaded Package shows
    connection: Any = None  # the connection passed (kept out of every report)

    def raised_line(self) -> str:
        if self.blocked:
            return self.blocked
        if self.raised is None:
            return ""
        name = type(self.raised).__name__
        text = " ".join(str(self.raised).split())
        return f"{self.raised_in or self.function}() raised {name}: {text[:600]}"


class Caller:
    """Makes each case's call once and keeps what came back."""

    def __init__(self, engine_module: str, warehouse: Warehouse, cases: dict[str, dict]) -> None:
        self.engine_module = engine_module
        self.warehouse = warehouse
        self.cases = cases
        self._engine: Engine | None = None
        self._engine_error: EngineMissing | None = None
        self._packages: dict[str, Any] = {}
        self._outcomes: dict[tuple[str, str], Outcome] = {}
        self.calls = 0
        self.seconds = 0.0

    # ------------------------------------------------------------ the engine
    def engine(self) -> Engine:
        if self._engine is None and self._engine_error is None:
            try:
                self._engine = Engine(self.engine_module)
            except EngineMissing as error:
                self._engine_error = error
        if self._engine_error is not None:
            raise self._engine_error
        assert self._engine is not None
        return self._engine

    def load(self, path: pathlib.Path, fresh: bool = False) -> Any:
        """The loaded Package of a folder: one per folder, shared by every case that uses it."""
        key = str(path)
        if fresh or key not in self._packages:
            try:
                loaded = self.engine().load_package(path)
            except EngineMissing:
                raise
            except Exception as error:  # noqa: BLE001  (kept, and raised again for every case that needs it)
                loaded = error
            if fresh:
                if isinstance(loaded, BaseException):
                    raise loaded
                return loaded
            self._packages[key] = loaded
        loaded = self._packages[key]
        if isinstance(loaded, BaseException):
            raise loaded
        return loaded

    def render(self, outcome: Outcome, include: Any = (), verbose: bool = False) -> str | None:
        """render_text of what came back, made once for each form asked. None when it could not be made
        (text_error says why).

        render_text(result, *, include=(), verbose=False) is compact by default. With no include and
        no verbose the runner calls render_text(result) and nothing else, so the default text is the
        one a caller gets who passes nothing; otherwise it passes exactly the keyword the case
        names."""
        include = tuple(include or ())
        key = (include, bool(verbose))
        plain = not include and not verbose
        if plain and (outcome.text is not None or outcome.text_error is not None):
            return outcome.text
        if key in outcome.texts or key in outcome.text_errors:
            if key in outcome.text_errors:
                outcome.text_error = outcome.text_errors[key]
            return outcome.texts.get(key)
        target = outcome.result
        if outcome.raised is not None and hasattr(outcome.raised, "report"):
            target = outcome.raised.report  # PackageInvalid carries a CheckReport
        if target is None or (outcome.kind == "load" and outcome.raised is None):
            outcome.text_error = "nothing to render (render_text takes a query result, a catalog, values, a check report or a profile)"
            return None
        asked: dict[str, Any] = {}
        if include:
            asked["include"] = include
        if verbose:
            asked["verbose"] = True
        how = (
            "render_text("
            + ", ".join(["result"] + [f"{name}={value!r}" for name, value in asked.items()])
            + ")"
        )
        error_text = None
        text = None
        try:
            text = self.engine().render_text(target, **asked)
        except Exception as error:  # noqa: BLE001
            error_text = (
                f"{how} raised {type(error).__name__}: {' '.join(str(error).split())[:400]}"
            )
        if error_text is None and not isinstance(text, str):
            error_text = f"{how} returned {type(text).__name__}, not text"
        if error_text is not None:
            outcome.text_error = error_text
            if not plain:
                outcome.text_errors[key] = error_text
            return None
        if plain:
            outcome.text = text
        else:
            outcome.texts[key] = text
        return text

    # ------------------------------------------------------------ one case
    def outcome(self, case_id: str, variant: str = "run") -> Outcome:
        key = (case_id, variant)
        if key not in self._outcomes:
            case = self.cases[case_id]
            started = time.perf_counter()
            self._outcomes[key] = self._ask(case, variant)
            self.calls += 1
            self.seconds += time.perf_counter() - started
        return self._outcomes[key]

    def _target(self, case: dict, variant: str) -> tuple[str, str | None]:
        """(package, dataset) the case is asked on: its own, or the renamed copy of Pigeon."""
        if variant == "renamed":
            package, dataset = bank.RENAMED[case["dataset"]]
            return package, dataset
        return case["package"], case.get("dataset")

    def _connection(self, spec: Any, dataset: str | None, case: dict | None = None) -> Any:
        """UNSET to pass no connection argument at all; otherwise the map, or the executor, to pass."""
        if spec is UNSET:
            if dataset is None:
                return UNSET
            variant = ((case or {}).get("setup") or {}).get("pg_database")
            return self.warehouse.connection(
                dataset, variant if self.warehouse.name == "postgres" else None
            )
        if spec == "none" or spec is None:
            return UNSET
        options = executor.asked(spec)
        if options is not None:
            if dataset is None or self.warehouse.name != "duckdb":
                raise WarehouseProblem(
                    "an executor case wraps the dataset's DuckDB file: it needs a dataset, on DuckDB"
                )
            faults = executor.option_problems(options)
            if faults:
                raise WarehouseProblem(
                    "the case's connection asks for an executor the runner cannot make: "
                    + "; ".join(faults)
                )
            schema = (self.warehouse.datasets.get(dataset) or {}).get("schema")
            return executor.DuckDBExecutor(self.warehouse.dataset_path(dataset), schema, options)
        return self.warehouse.fill(copy.deepcopy(spec), dataset)

    def _view(self, case: dict) -> Any:
        view = case.get("caller_view")
        if view is None:
            return None
        model = self.engine().CallerView
        try:
            given = bank.common.unmark(copy.deepcopy(view))  # {$uuid: <text>} -> uuid.UUID
            if hasattr(model, "model_validate"):
                return model.model_validate(given)
            return model(**given)
        except Exception as error:  # noqa: BLE001
            raise WarehouseProblem(
                "the engine's CallerView did not take the case's caller_view "
                f"({type(error).__name__}: {' '.join(str(error).split())[:300]}). A view is "
                "hidden_names, row_conditions, shared and sees_sql"
            ) from error

    def _ask(self, case: dict, variant: str) -> Outcome:
        kind = case["kind"]
        out = Outcome(case_id=case["id"], variant=variant, kind=kind, function=FUNCTION[kind])
        setup = case.get("setup") or {}
        try:
            engine = self.engine()
            package, dataset = self._target(case, variant)
            path = self.warehouse.package_path(package, dataset)
            out.package_path = str(path)
            plan = self._plan(case, variant, engine, path, dataset, out)
        except (EngineMissing, WarehouseProblem) as error:
            out.blocked = str(error)
            return out
        except Exception as error:  # noqa: BLE001  (the package the case needs did not load)
            out.raised = error
            out.raised_in = (
                "load_package" if kind in ("query", "catalog", "values") else out.function
            )
            self._read(out, self.engine())  # a PackageInvalid's findings, for the report
            return out

        holder = None
        saved_env: dict[str, str | None] = {}
        saved_cwd = os.getcwd()
        elsewhere = None
        try:
            holder = (
                self._hold_read_only(dataset)
                if setup.get("other_process") == "holds_read_only"
                else None
            )
            saved_env = self._set_env(setup.get("env") or {}, dataset)
        except WarehouseProblem as error:
            if holder is not None:
                self._release(holder)
            out.blocked = str(error)
            return out
        try:
            if plan.get("cwd"):
                os.chdir(plan["cwd"])
            elif setup.get("cwd") == "elsewhere":
                elsewhere = tempfile.mkdtemp(prefix="cases-cwd-")
                os.chdir(elsewhere)
            watch = None
            if setup.get("warehouse_log"):
                from .warehouse_log import LogWatch

                watch = LogWatch(self.warehouse)
                watch.start()
            out.before = dt.datetime.now(dt.UTC)
            started = time.perf_counter()
            try:
                threads = setup.get("threads")
                if threads and threads > 1:
                    replies = self._at_once(plan["make"], threads)
                    out.result = replies[0]
                    out.others = [dump(r) for r in replies[1:]]
                elif kind == "load":
                    out.result = self._bounded(plan["make"], LOAD_SECONDS)
                else:
                    out.result = plan["make"]()
            except Exception as error:  # noqa: BLE001  (every exception is the case's to score)
                out.raised = error
                out.raised_in = out.raised_in or plan.get("raised_in", out.function)
            out.seconds = time.perf_counter() - started
            out.after = dt.datetime.now(dt.UTC)
            if watch is not None:
                seen = watch.stop()
                out.log_problems = watch.problems(
                    list(setup["warehouse_log"]), seen, (case.get("args") or {}).get("query_tag")
                )
        finally:
            os.chdir(saved_cwd)
            self._restore_env(saved_env)
            if holder is not None:
                self._release(holder)
            if elsewhere is not None:
                import shutil

                shutil.rmtree(elsewhere, ignore_errors=True)

        self._read(out, engine)
        return out

    def _plan(
        self,
        case: dict,
        variant: str,
        engine: Engine,
        path: pathlib.Path,
        dataset: str | None,
        out: Outcome,
    ) -> dict[str, Any]:
        """What to call, as a function with no arguments, so threads and setup can wrap it."""
        kind = case["kind"]
        setup = case.get("setup") or {}
        call = copy.deepcopy(case.get("call"))
        fresh = setup.get("cwd") == "elsewhere"

        if kind == "load":
            how = setup.get("load_path")
            if how == "empty":
                # load_package("") asked from inside a package folder: the empty string is a path
                # that does not exist, never the working folder.
                out.arguments = {"path": "", "working folder": f"packages/{path.name}"}
                return {"make": lambda: engine.load_package(""), "cwd": str(path)}
            if how == "missing":
                gone = path.parent / f"{path.name}-no-such-folder"
                out.arguments = {"path": f"packages/{gone.name}"}
                return {"make": lambda: engine.load_package(gone)}
            if how == "null_byte":
                # A path the system refuses: it holds a null byte. Read without the byte it still
                # names no folder, so no engine passes by dropping it.
                nul = str(path.parent / f"{path.name}-no-such-folder") + "\x00"
                out.arguments = {"path": f"packages/{path.name}-no-such-folder + a null byte"}
                return {"make": lambda: engine.load_package(nul)}
            if how == "too_long":
                # A path the system refuses: its last part is 300 characters, past every file
                # system's 255 (the same reply, and no text prints more than 200 characters of it).
                long_one = path.parent / TOO_LONG_PART
                out.arguments = {"path": f"packages/{TOO_LONG_PART[:12]}... (300 characters)"}
                return {"make": lambda: engine.load_package(long_one)}
            out.arguments = {"path": f"packages/{path.name}"}
            return {"make": lambda: engine.load_package(path)}

        rebuilt = setup.get("package") == "rebuilt_from_dump"
        not_a_package = setup.get("package") == "not_a_package"
        relative = setup.get("load_path") == "relative"

        def given(loaded: Any) -> Any:
            """The Package the function is handed: the loaded one, or one rebuilt from its own dump
            (every public function given such a one raises TypeError)."""
            if not_a_package:
                return 42  # A whole number where the package is due
            if not rebuilt:
                return loaded
            out.raised_in = "the rebuilding of the Package from its dump"
            again = type(loaded).model_validate(loaded.model_dump())
            out.raised_in = ""
            return again

        def load_relative() -> Any:
            """load_package by a relative path, from the folder that holds the package folder. The
            caller then changes folder before it asks: _ask's cwd: elsewhere."""
            before = os.getcwd()
            os.chdir(path.parent)
            try:
                loaded = engine.load_package(pathlib.Path(path.name))
            finally:
                os.chdir(before)
            root = getattr(loaded, "root", None)
            if root is None or not os.path.isabs(str(root)):
                out.setup_problems.append(
                    f"Package.root of a package loaded by the relative path {path.name!r} is "
                    f"{str(root)!r}: it must be the resolved absolute path of the folder"
                )
            elif os.path.realpath(str(root)) != os.path.realpath(str(path)):
                out.setup_problems.append(
                    "Package.root of a package loaded by a relative path does not resolve to "
                    "the folder that was loaded"
                )
            return loaded

        if kind == "query":
            args = dict(case.get("args") or {})
            kwargs: dict[str, Any] = {}
            view = self._view(case)
            if view is not None:
                kwargs["caller_view"] = view
            if "dry_run" in args:
                kwargs["dry_run"] = args["dry_run"]
            if variant == "dry_run":
                kwargs["dry_run"] = True
            for name in ("timeout_s", "query_tag"):
                if name in args:
                    kwargs[name] = args[name]
            connection = self._connection(args.get("connection", UNSET), dataset, case)
            out.connection = None if connection is UNSET else connection
            out.executor = connection if isinstance(connection, executor.DuckDBExecutor) else None
            shown = {k: v for k, v in kwargs.items() if k != "caller_view"}
            if case.get("caller_view") is not None:
                shown["caller_view"] = case["caller_view"]
            shown["connection"] = self._shown_connection(args.get("connection", UNSET), connection)
            out.arguments = shown

            def make_query() -> Any:
                loaded = given(self.load(path, fresh=fresh))
                extra = dict(kwargs)
                if connection is not UNSET:
                    extra["connection"] = copy.deepcopy(connection)
                return engine.query(loaded, copy.deepcopy(call), **extra)

            if relative:
                early = load_relative()  # loaded here, before _ask changes folder; asked after

                def make_query_after_move() -> Any:
                    extra = dict(kwargs)
                    if connection is not UNSET:
                        extra["connection"] = copy.deepcopy(connection)
                    return engine.query(early, copy.deepcopy(call), **extra)

                return {"make": make_query_after_move}
            if not fresh:
                self.load(path)  # a package that does not load fails here, as load_package's
            return {"make": make_query}

        call = call or {}
        spec = call.pop("connection", UNSET)
        view = self._view(case)

        if kind == "catalog":
            kwargs = dict(call)
            if view is not None:
                kwargs["caller_view"] = view
            out.arguments = {
                **call,
                **({"caller_view": case["caller_view"]} if view is not None else {}),
            }
            loaded = self.load(path)
            return {"make": lambda: engine.catalog(given(loaded), **kwargs)}

        connection = self._connection(spec, dataset, case)
        out.connection = None if connection is UNSET else connection
        out.executor = connection if isinstance(connection, executor.DuckDBExecutor) else None
        shown = {**call, "connection": self._shown_connection(spec, connection)}
        if view is not None:
            shown["caller_view"] = case["caller_view"]
        out.arguments = shown

        def with_connection(kwargs: dict[str, Any]) -> dict[str, Any]:
            if connection is not UNSET:
                kwargs = {**kwargs, "connection": copy.deepcopy(connection)}
            return kwargs

        if kind == "values":
            name = call.pop("name")
            kwargs = dict(call)
            if view is not None:
                kwargs["caller_view"] = view
            loaded = self.load(path)
            return {"make": lambda: engine.values(given(loaded), name, **with_connection(kwargs))}

        # A function given the package's path, on a path that names no folder: a folder that does
        # not exist, or the empty string asked from inside the package's folder.
        how = setup.get("load_path")
        given_path: Any = path
        from_inside = None
        if how == "missing":
            given_path = path.parent / f"{path.name}-no-such-folder"
            shown["path"] = f"packages/{given_path.name}"
        elif how == "empty":
            given_path, from_inside = "", str(path)
            shown.update({"path": "", "working folder": f"packages/{path.name}"})

        if kind == "check":
            plan: dict[str, Any] = {}
            compare_to = call.get("compare_to")
            if isinstance(compare_to, str) and not os.path.isabs(compare_to):
                # A baseline written relative to the package's own folder (../pigeon): make sure it sits
                # there, and make the call from that folder, so the path means the same either way.
                self.warehouse.sibling_path(
                    case["package"], dataset, pathlib.PurePosixPath(compare_to).name
                )
                plan["cwd"] = str(path)
            plan["make"] = lambda: engine.check_package(given_path, **with_connection(dict(call)))
            if from_inside:
                plan["cwd"] = from_inside
            return plan

        if kind == "contract":
            plan = {
                "make": lambda: engine.export_contract(given_path, **with_connection(dict(call)))
            }
            return {**plan, "cwd": from_inside} if from_inside else plan

        if kind == "profile":
            table = call.pop("table", None)
            plan = {
                "make": lambda: engine.profile(given_path, table, **with_connection(dict(call)))
            }
            return {**plan, "cwd": from_inside} if from_inside else plan

        raise WarehouseProblem(f"the runner does not know the kind {kind!r}")

    @staticmethod
    def _bounded(make: Any, seconds: float) -> Any:
        """make() with a time bound. A load that gives no reply within it fails the case with
        LoadTimeout (ten levels of aliases in a file of a few hundred bytes must not hang the
        loader). The thread is left to finish on its own; it is a daemon, so it cannot keep the run
        open."""
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["result"] = make()
            except BaseException as error:  # noqa: BLE001  (handed to the caller as it is)
                box["error"] = error

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(seconds)
        if worker.is_alive():
            raise LoadTimeout(
                f"load_package gave no reply within {seconds:g} seconds (the runner's load bound)"
            )
        if "error" in box:
            raise box["error"]
        return box.get("result")

    @staticmethod
    def _shown_connection(spec: Any, connection: Any) -> str:
        """How the report names the connection passed. It never prints a value of it."""
        if connection is UNSET:
            return "none passed"
        if spec is UNSET:
            return "the dataset's own"
        if isinstance(connection, executor.DuckDBExecutor):
            return "an executor over the dataset's DuckDB file, supports_parameters " + (
                str(connection.supports_parameters).lower()
                if hasattr(connection, "supports_parameters")
                else "absent"
            )
        return (
            "the case's own map, keys " + ", ".join(sorted(map(str, connection)))
            if isinstance(connection, dict)
            else "the case's own"
        )

    def _read(self, out: Outcome, engine: Engine) -> None:
        """Put what came back into its JSON form, and pull the findings out where the kind has them."""
        if out.raised is not None:
            error = out.raised
            if isinstance(error, engine.PackageInvalid) and hasattr(error, "report"):
                out.reply = dump(error.report)
                static = (
                    (out.reply or {}).get("static") or {} if isinstance(out.reply, dict) else {}
                )
                out.findings = list(static.get("findings") or [])
            elif isinstance(error, engine.ArgumentInvalid):
                out.findings = [dump(f) for f in (getattr(error, "findings", None) or [])]
            return
        try:
            out.reply = dump(out.result)
        except Exception as error:  # noqa: BLE001
            out.raised = error
            out.raised_in = "model_dump"
            return
        if out.kind == "load" and isinstance(out.reply, dict):
            out.findings = list(out.reply.get("findings") or [])

    # ------------------------------------------------------------ what setup arranges
    def _set_env(self, env: dict[str, Any], dataset: str | None) -> dict[str, str | None]:
        """Set (or, for null, unset) the environment variables a case asks for. Returns what was there."""
        filled = {
            name: (None if value is None else str(self.warehouse.fill(value, dataset)))
            for name, value in env.items()
        }
        saved: dict[str, str | None] = {}
        for name, value in filled.items():
            saved[name] = os.environ.get(name)
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        return saved

    @staticmethod
    def _restore_env(saved: dict[str, str | None]) -> None:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _hold_read_only(self, dataset: str | None) -> subprocess.Popen:
        """A second process that holds its own read-only connection to the dataset file."""
        if dataset is None:
            raise WarehouseProblem("setup.other_process needs a dataset")
        path = self.warehouse.dataset_path(dataset)
        code = (
            "import sys, duckdb\n"
            "con = duckdb.connect(sys.argv[1], read_only=True)\n"
            "con.execute('select 1').fetchall()\n"
            "print('holding', flush=True)\n"
            "sys.stdin.read()\n"
        )
        holder = subprocess.Popen(
            [sys.executable, "-I", "-c", code, str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        line = holder.stdout.readline() if holder.stdout else ""
        if line.strip() != "holding":
            holder.kill()
            raise WarehouseProblem("the second process could not open the dataset file read-only")
        return holder

    @staticmethod
    def _release(holder: subprocess.Popen) -> None:
        try:
            if holder.stdin:
                holder.stdin.close()
            holder.wait(timeout=10)
        except Exception:  # noqa: BLE001
            holder.kill()

    @staticmethod
    def _at_once(make: Any, count: int) -> list[Any]:
        """count threads make the same call at the same moment; every reply is returned, or the first error."""
        gate = threading.Barrier(count)
        replies: list[Any] = [None] * count
        errors: list[BaseException] = []

        def work(index: int) -> None:
            try:
                gate.wait(timeout=30)
                replies[index] = make()
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        workers = [threading.Thread(target=work, args=(i,)) for i in range(count)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        if errors:
            raise errors[0]
        return replies
