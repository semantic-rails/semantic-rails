"""What both 0.4.0 MCP servers share: the stdio transport, the tool table and the failure replies.

For the Query MCP and the Architect MCP alike:

- One MCP server over stdio, built on the MCP SDK's low-level server, whose tools are listed
  exactly as each server declares them: a name, a description and a typed input schema.
- The JSON reader: a tool call that sends one key twice is seen before the SDK keeps only the last
  value. The transport records, for that request, the arguments as JSON text with every key as
  sent, so the Query tool can hand the text to `query()`, which refuses the repeat as
  `invalid_request` at that key; any other tool refuses it as a tool error.
- A parameter sent as `null` is read as left out, on both servers. A number JSON cannot hold
  (`1e400`, `NaN`), which the SDK writes as null, reaches the tool as sent, so the engine refuses
  it rather than reading it as left out.
- `isError` is true only when the server could not run the function at all: the arguments do not
  fit the part of the input schema the server holds them to (a parameter the tool does not have, a
  required one missing), the package does not load, or the engine stopped on an error of its
  own. Such a reply names no table and holds no stack
  trace; the operator's log (stderr) gets the frames, never the exception's text, which may hold a
  value. The same goes for a message the SDK cannot use: the log says that one came, not what was
  in it.
- Clients send calls in parallel. The Query MCP runs up to `CALLS_AT_ONCE` of them together and
  the Architect MCP, which writes files, one at a time; a call waits for its turn before its
  timeout starts. Two calls give the same result in any order, and each reply is written whole, by
  one task, under its own request id.
- A client may cancel a call at any moment. One that waits for its turn is never run, and one that
  runs ends without its reply: both are answered as cancelled. A cancellation changes nothing for
  a call that the server has read and not begun, which the SDK does not know yet, nor for one that
  has its reply (`_Outbox`): both are answered as usual.
- A line that cannot be read as a JSON-RPC message, but whose request id can, is answered with a
  JSON-RPC error for that id, so the call does not wait for ever.

Every engine name used here comes from `semantic_rails` itself.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import traceback
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from io import TextIOWrapper
from pathlib import Path
from typing import Any, TypeGuard, cast

import anyio
import anyio.lowlevel
import anyio.to_thread
import jsonschema
import mcp.types as types
from anyio.abc import ObjectSendStream
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.server.lowlevel import Server
from mcp.shared.message import SessionMessage

from semantic_rails import ArgumentInvalid, CheckReport, PackageInvalid, render_text
from semantic_rails._connection_deadline import memory_bytes

# At most 200 ASCII letters, digits, spaces and _ - . : = , /. The rule a `query_tag` is held to;
# a start flag that breaks it stops the server.
QUERY_TAG = re.compile(r"[A-Za-z0-9 _\-.:=,/]{0,200}")
QUERY_TAG_RULE = "a query tag is at most 200 ASCII letters, digits, spaces and _ - . : = , /"
_ECHO = 60  # the most characters of an agent's own word a reply repeats

# The calls one Query MCP server runs together. A call holds one warehouse connection and sends its
# statements one after another, so this is also the most statements one server has running in a
# warehouse: enough for the few questions an agent sends together, and half of the 8 that a
# Snowflake warehouse runs before it queues, so one agent leaves room for the other users.
CALLS_AT_ONCE = 4


class Refused(Exception):
    """A function that could not run for a reason the agent or the operator can act on: a tool
    error whose text is this message, which names no table and echoes no value."""

    def __init__(self, text: str, code: str) -> None:
        super().__init__(text)
        self.text = text
        self.code = code


def safe_text(text: str) -> str:
    """Text that can be written as UTF-8: a surrogate pair written as two escapes (YAML's or
    JSON's `\\ud83d\\ude00`) becomes its character; a lone half becomes U+FFFD."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def safe(value: Any) -> Any:
    """`safe_text` of every string in a reply's text or typed half, keys included."""
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, dict):
        return {safe(key): safe(inner) for key, inner in value.items()}
    if isinstance(value, list | tuple):
        return [safe(inner) for inner in value]
    return value


def shown(word: str) -> str:
    """An agent's own word as a reply repeats it: one line, at most `_ECHO` characters."""
    flat = " ".join(word.split())
    return flat if len(flat) <= _ECHO else flat[: _ECHO - 3] + "..."


@dataclass(frozen=True)
class Reply:
    """What one tool call returns: one text block, the typed result when the server sends it, and
    whether it is a tool error."""

    text: str
    structured: dict[str, Any] | None = None
    is_error: bool = False


@dataclass(frozen=True)
class Repeats:
    """A tool call that sent a key twice: the arguments with every key as sent, and the place of
    each repeated key, written as a place (`time.from`)."""

    arguments: Any  # the arguments object, read with every pair kept
    places: tuple[str, ...]  # inside the arguments
    outside: tuple[str, ...] = ()  # in the call's params, outside the arguments: params.name

    def text(self, leave_out: tuple[str, ...] = ()) -> str:
        """The arguments as JSON text, every key as sent, without the top-level keys named and
        without a top-level key sent as null, which is read as left out."""
        kept = _Pairs(
            (key, value)
            for key, value in self.arguments
            if key not in leave_out and value is not None
        )
        return _as_text(kept)


@dataclass(frozen=True)
class Tool:
    """One tool: its listing, and the function that answers a call that fits its schema."""

    name: str
    description: str
    schema: dict[str, Any]
    run: Callable[[dict[str, Any], Repeats | None], Reply]
    # The part of the schema the server holds a call to; None: all of it. The `query` tools hold
    # back the call's keys, which `query()` reads and refuses with a fix; `catalog` and `values`
    # hold back their arguments' types, which the tool refuses with a fix of its own.
    holds: dict[str, Any] | None = None

    @property
    def checked(self) -> dict[str, Any]:
        return self.schema if self.holds is None else self.holds


@dataclass
class _Stash:
    """The repeats seen by the transport, kept per request id until that request is handled."""

    by_request: dict[Any, Repeats] = field(default_factory=dict)
    # The arguments of a call that sends a number JSON cannot hold (1e400, NaN), read as Python
    # reads them, kept per request id: the SDK writes such a number as null, which reads as left
    # out, so the engine would answer with the default where such a number is to be refused,
    # never coerced.
    non_finite: dict[Any, dict[str, Any]] = field(default_factory=dict)


# ---------------------------------------------------------------- the JSON reader


class _Pairs(list[tuple[str, Any]]):
    """One JSON object with every key as sent, in order, a repeated one included."""


def _repeated_places(value: Any, place: tuple[str | int, ...] = ()) -> list[str]:
    found: list[str] = []
    if isinstance(value, _Pairs):
        seen: set[str] = set()
        for key, inner in value:
            if key in seen:
                where = _place((*place, key))
                if where not in found:
                    found.append(where)
            seen.add(key)
            found.extend(_repeated_places(inner, (*place, key)))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            found.extend(_repeated_places(inner, (*place, index)))
    return found


def _place(parts: tuple[str | int, ...]) -> str:
    """A place as written: keys joined by dots, a list index in brackets."""
    text = ""
    for part in parts:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else part)
    return text


def _as_text(value: Any) -> str:
    """JSON text of a value read with `_Pairs`, every key kept as sent."""
    if isinstance(value, _Pairs):
        return "{" + ", ".join(f"{json.dumps(k)}: {_as_text(v)}" for k, v in value) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_as_text(v) for v in value) + "]"
    return json.dumps(value)


def note_repeats(line: str, stash: _Stash) -> None:
    """Record a `tools/call` that sends a key twice, in its arguments or in its params; forget any
    earlier record of the same request id. A line nested too deep to walk is left to the SDK."""
    try:
        message = json.loads(line, object_pairs_hook=_Pairs)
        if not isinstance(message, _Pairs):
            return
        top = dict(message)
        request_id = top.get("id")
        if top.get("method") != "tools/call" or not _is_request_id(request_id):
            return
        stash.by_request.pop(request_id, None)
        params = top.get("params")
        if not isinstance(params, _Pairs):
            return
        arguments = dict(params).get("arguments")
        found = _repeated_places(params)
        inside = tuple(p[len("arguments.") :] for p in found if p.startswith("arguments."))
        outside = tuple(f"params.{p}" for p in found if not p.startswith("arguments."))
        if inside or outside:
            stash.by_request[request_id] = Repeats(arguments, inside, outside)
    except (ValueError, RecursionError):
        return  # the SDK reports a line it cannot read


def note_non_finite(line: str, stash: _Stash) -> None:
    """Record the arguments of a `tools/call` that holds a number that is not finite, as sent;
    forget any earlier record of the same request id."""
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return  # the SDK reports a line it cannot read
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return
    request_id = message.get("id")
    if not _is_request_id(request_id):
        return
    stash.non_finite.pop(request_id, None)
    params = message.get("params")
    arguments = params.get("arguments") if isinstance(params, dict) else None
    try:
        if isinstance(arguments, dict) and _holds_non_finite(arguments):
            stash.non_finite[request_id] = arguments
    except RecursionError:
        return


def _holds_non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_holds_non_finite(inner) for inner in value.values())
    if isinstance(value, list):
        return any(_holds_non_finite(inner) for inner in value)
    return False


def _is_request_id(value: Any) -> TypeGuard[int | str]:
    return isinstance(value, int | str) and not isinstance(value, bool)


def unreadable_reply(line: str) -> types.JSONRPCMessage | None:
    """A JSON-RPC error for a request the SDK cannot read, when its id can still be read."""
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(message, dict) or "method" not in message:
        return None
    request_id = message.get("id")
    if not _is_request_id(request_id):
        return None
    error = types.ErrorData(
        code=types.INVALID_REQUEST,
        message="The request could not be read as a JSON-RPC request of MCP; nothing was run.",
    )
    return types.JSONRPCMessage(types.JSONRPCError(jsonrpc="2.0", id=request_id, error=error))


@dataclass(eq=False)
class _Outbox(ObjectSendStream[SessionMessage]):
    """The messages on their way to the client, as the SDK's session sends them, without waiting.

    The SDK ends its server, and every other call, when a cancellation reaches a call that waits in
    `send`; anyio's own stream waits there for a moment even when it has room. Here a call is
    finished, and out of a cancellation's reach, in the step in which it hands over its reply.

    Nothing limits how many wait here for a client that does not read: one for each message it
    sent that has an answer. A call that waited in `send` would hold its reply just the same."""

    queue: MemoryObjectSendStream[SessionMessage]  # without a limit, so it always has room

    async def send(self, item: SessionMessage) -> None:
        self.queue.send_nowait(item)

    async def aclose(self) -> None:
        self.queue.close()


@asynccontextmanager
async def _stdio(
    stash: _Stash,
) -> AsyncIterator[
    tuple[
        MemoryObjectReceiveStream[SessionMessage | Exception],
        _Outbox,
    ]
]:
    """The SDK's stdio transport (`mcp.server.stdio`), with the repeat check before each message is
    read into the SDK's model."""
    stdin = anyio.wrap_file(TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace"))
    stdout = anyio.wrap_file(TextIOWrapper(sys.stdout.buffer, encoding="utf-8"))
    read_writer: MemoryObjectSendStream[SessionMessage | Exception]
    read_stream: MemoryObjectReceiveStream[SessionMessage | Exception]
    write_stream: MemoryObjectSendStream[SessionMessage]
    write_reader: MemoryObjectReceiveStream[SessionMessage]
    read_writer, read_stream = anyio.create_memory_object_stream(0)
    write_stream, write_reader = anyio.create_memory_object_stream(math.inf)

    async def read_lines() -> None:
        async with read_writer, _Outbox(write_stream.clone()) as answer_writer:
            async for line in stdin:
                note_repeats(line, stash)
                note_non_finite(line, stash)
                try:
                    message = types.JSONRPCMessage.model_validate_json(line)
                except Exception as error:
                    reply = unreadable_reply(line)
                    if reply is None:  # the SDK reports a line it cannot read
                        await read_writer.send(error)
                    else:
                        await answer_writer.send(SessionMessage(reply))
                    continue
                await read_writer.send(SessionMessage(message))

    async def write_lines() -> None:
        async with write_reader:
            async for session_message in write_reader:
                text = _written(session_message.message)
                if text is None:
                    continue
                await stdout.write(text + "\n")
                await stdout.flush()

    async with anyio.create_task_group() as group:
        group.start_soon(read_lines)
        group.start_soon(write_lines)
        yield read_stream, _Outbox(write_stream)


def _without_values(line: logging.LogRecord) -> bool:
    """The SDK logs a message it cannot use with the caller's values in it. Of its lines, keep the
    place in the SDK and, for an exception, the frames."""
    if Path(line.pathname).is_relative_to(Path(types.__file__).parent):
        line.msg = f"the MCP SDK could not use a message: {line.filename}, line {line.lineno}"
        line.args = None
        if line.exc_info:
            line.exc_text = "".join(traceback.format_tb(line.exc_info[2]))
            line.exc_info = None
    return True


def _written(message: types.JSONRPCMessage) -> str | None:
    """One message as a line of JSON. A message that cannot be written does not end the server:
    a reply becomes a JSON-RPC error for its id, anything else is dropped; the log says which."""
    try:
        return message.model_dump_json(by_alias=True, exclude_none=True)
    except Exception as error:
        print(
            f"a message could not be written: {type(error).__name__}", file=sys.stderr, flush=True
        )
    inner = message.root
    if not isinstance(inner, types.JSONRPCResponse | types.JSONRPCError):
        return None
    failed = types.ErrorData(
        code=types.INTERNAL_ERROR, message="The reply could not be written as UTF-8 JSON."
    )
    reply = types.JSONRPCError(jsonrpc="2.0", id=inner.id, error=failed)
    return types.JSONRPCMessage(reply).model_dump_json(by_alias=True, exclude_none=True)


# ---------------------------------------------------------------- the server


ShowReport = Callable[[CheckReport], str]


def serve(
    name: str,
    version: str,
    instructions: str,
    tools: list[Tool],
    *,
    typed: bool = False,
    author: ShowReport | None = None,
    at_once: int = CALLS_AT_ONCE,
) -> None:
    """Serve the tools over stdio until the client closes the stream. `typed` is the Query
    server's `--typed`: every failure then carries its structured half too. `author` is given on
    the Architect, whose reader writes the package: a package that does not load is answered with
    its check report, as `author` writes it; the Query server's agent gets the count of errors
    only. `at_once` is how many calls may run together."""
    anyio.run(_serve, name, version, instructions, tools, typed, author, at_once)


async def _serve(
    name: str,
    version: str,
    instructions: str,
    tools: list[Tool],
    typed: bool,
    author: ShowReport | None,
    at_once: int,
) -> None:
    server: Server[Any, Any] = Server(name, version=version, instructions=instructions)
    by_name = {tool.name: tool for tool in tools}
    listing = [
        types.Tool(name=tool.name, description=tool.description, inputSchema=tool.schema)
        for tool in tools
    ]
    stash = _Stash()
    turns = anyio.CapacityLimiter(at_once)  # given in the order the calls came
    for logger in ("", "mcp.server.lowlevel.server"):  # the loggers the SDK writes to
        logging.getLogger(logger).addFilter(_without_values)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return listing

    @server.call_tool(validate_input=False)
    async def call_tool(tool_name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        request_id = server.request_context.request_id
        repeats = stash.by_request.pop(request_id, None)
        arguments = stash.non_finite.pop(request_id, arguments)
        tool = by_name.get(tool_name)
        if repeats is not None and repeats.outside:
            text = f"{', '.join(repeats.outside)} is sent twice; send it once."
            reply = _failed(text, {"failure": "key_sent_twice"}, typed)
        elif tool is None:
            text = f"There is no tool named {shown(tool_name)}; the tools are {', '.join(by_name)}."
            reply = _failed(text, {"failure": "unknown_tool"}, typed)
        else:
            reply = await anyio.to_thread.run_sync(
                lambda: answer(tool, arguments, repeats, typed=typed, author=author),
                limiter=turns,
            )
            # A call cancelled while it ran has had its reply (the SDK's "Request cancelled"): end
            # here, since a second reply to it stops the SDK's server, and every other call's.
            await anyio.lowlevel.checkpoint_if_cancelled()
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=safe_text(reply.text))],
            structuredContent=safe(reply.structured),
            isError=reply.is_error,
        )

    async with _stdio(stash) as (read_stream, outbox):
        # The SDK names anyio's own stream, and uses what every send stream has.
        write_stream = cast(MemoryObjectSendStream[SessionMessage], outbox)
        await server.run(read_stream, write_stream, server.create_initialization_options())


def answer(
    tool: Tool,
    arguments: Mapping[str, Any],
    repeats: Repeats | None,
    *,
    typed: bool,
    author: ShowReport | None = None,
) -> Reply:
    """Check the arguments against the part of the tool's schema the server holds them to, then
    run it; never raises. A parameter sent as null is left out first."""
    try:
        given = left_out_nulls(arguments)
        problem = schema_problem(tool.checked, given)
        if problem is not None:
            return _failed(f"{tool.name}: {problem}", {"failure": "input_schema"}, typed)
        return tool.run(whole_numbers(tool.checked, given), repeats)
    except Exception as error:
        return failure(tool.name, error, typed=typed, author=author)


def left_out_nulls(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments without the parameters sent as null: a null for an optional parameter is
    the parameter left out, and a null for a required one is a required one missing."""
    return {key: value for key, value in arguments.items() if value is not None}


def whole_numbers(schema: dict[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments, with a top-level parameter that the server holds to `integer` and that is
    sent as a whole float (2.0, which JSON Schema counts as an integer) passed on as an int. A
    parameter the server does not hold to a type goes to the engine as sent, so a float there is
    the engine's to refuse, never truncated."""
    properties = schema.get("properties", {})
    return {
        key: int(value)
        if isinstance(value, float)
        and value.is_integer()
        and properties.get(key, {}).get("type") == "integer"
        else value
        for key, value in arguments.items()
    }


def schema_problem(schema: dict[str, Any], arguments: Mapping[str, Any]) -> str | None:
    """Where the arguments break the input schema, in words that echo no value sent: only the
    sentence for the rule that failed is built."""
    error = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(schema).iter_errors(dict(arguments))
    )
    if error is None:
        return None
    path = tuple(error.absolute_path)
    where = _place(path) or "the arguments"
    rule, value = str(error.validator), error.validator_value
    if rule == "required":
        sent = error.instance if isinstance(error.instance, dict) else {}
        missing = [_place((*path, name)) for name in value if name not in sent]
        return f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required."
    if rule == "additionalProperties":
        known = sorted(error.schema.get("properties", {}))
        sent = error.instance if isinstance(error.instance, dict) else {}
        extra = ", ".join(sorted(shown(str(key)) for key in sent if key not in known)[:3])
        takes = f"it takes {', '.join(known)}" if known else "it takes no key"
        if not path:
            return f"{extra} is not a parameter of this tool; {takes}."
        return f"{where} has no key {extra}; {takes}."
    if rule == "type":
        kinds = " or ".join(value) if isinstance(value, list) else str(value)
        return f"{where} must be of type {kinds}."
    if rule == "enum":
        return f"{where} must be one of {', '.join(json.dumps(v) for v in value)}."
    if rule in _BOUNDS:
        return _BOUNDS[rule].format(where=where, value=value)
    return f"{where} must have the form the input schema gives ({rule})."


_BOUNDS = {
    "minimum": "{where} must be at least {value}.",
    "maximum": "{where} must be at most {value}.",
    "minLength": "{where} must be at least {value} characters long.",
    "maxLength": "{where} must be at most {value} characters long.",
    "minItems": "{where} must hold at least {value} items.",
    "maxItems": "{where} must hold at most {value} items.",
}


def failure(
    tool_name: str, error: Exception, *, typed: bool, author: ShowReport | None = None
) -> Reply:
    """A tool error for a function that could not run. It names no table
    and holds no stack. With `typed`, the text is one line and the failure is the structured
    half. A package that does not load is shown as its check report to an `author` (the
    Architect), written by `author`; the Query server's agent is told how many errors there are
    and where the package's author sees them, since the report names model files."""
    if isinstance(error, Refused):
        return _failed(error.text, {"failure": error.code}, typed)
    if isinstance(error, PackageInvalid):
        report = error.report
        errors = sum(1 for finding in report.static.findings if finding.severity == "error")
        if author is not None:
            return Reply(author(report), is_error=True)
        text = (
            f"package_invalid: the package does not load ({errors} "
            f"{'error' if errors == 1 else 'errors'} in its files), so no question can be "
            "answered; its author sees each with semantic-rails check."
        )
        return _failed(text, {"failure": "package_invalid", "errors": errors}, typed)
    if isinstance(error, ArgumentInvalid):
        problems = "; ".join(finding.problem for finding in error.findings)
        return _failed(f"argument_invalid: {problems}", {"failure": "argument_invalid"}, typed)
    frames = "".join(traceback.format_tb(error.__traceback__))
    print(f"{tool_name}: {type(error).__name__}\n{frames}", file=sys.stderr, flush=True)
    text = (
        f"internal_error: the engine stopped on an error of its own while running {tool_name}. "
        "The server's log names where."
    )
    return _failed(text, {"failure": "internal_error"}, typed)


def _failed(text: str, details: dict[str, Any], typed: bool) -> Reply:
    return Reply(text, structured=details if typed else None, is_error=True)


def text_of(result: Any, include: Sequence[str] = ()) -> str:
    """`render_text` of a typed result, compact unless `include` names a section to add. The
    words go to it as given: one it does not know is its own refusal."""
    words: Any = include
    return render_text(result, include=words)


def add_memory_flag(parser: argparse.ArgumentParser) -> None:
    """The operator's `--duckdb-memory-limit`, the same on both servers."""
    parser.add_argument(
        "--duckdb-memory-limit",
        type=memory_bytes,
        default="1GB",
        metavar="SIZE",
        help="embedded DuckDB buffer limit, e.g. 512MB or 2GiB (default 1GB)",
    )


def check_start_flags(timeout_s: float | None, query_tag: str | None) -> str | None:
    """The operator's `--timeout-s` and `--query-tag`: the problem
    that stops the server at start, or None."""
    if timeout_s is not None and not (math.isfinite(timeout_s) and timeout_s > 0):
        return "--timeout-s is a finite number of seconds above 0"
    if query_tag is not None and not QUERY_TAG.fullmatch(query_tag):
        return f"--query-tag breaks the rule: {QUERY_TAG_RULE}"
    return None
