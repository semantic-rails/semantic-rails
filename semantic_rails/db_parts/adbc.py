"""Arrow execution under the warehouse adapter contract.

Postgres is qualified; Snowflake (``snowflake_adbc``) is opt-in.
Credentials stay in memory and are never interpolated into query SQL.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from ipaddress import IPv4Address, IPv6Address
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..dialects import (
    POSTGRES_CONNECTION_OPTIONS,
    SNOWFLAKE_ADBC_CONNECTION_OPTIONS,
    SNOWFLAKE_WEEK_START,
    backslash_escaped_string_literal,
    dialect_for_warehouse,
    snowflake_adbc_connect_errors,
)
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import (
    PreparedQuery,
    check_postgres_parameters,
    check_snowflake_parameters,
    checked_bound_values,
)
from .base import (
    QueryRows,
    WarehouseAdapter,
    _limit_max_rows,
    _limit_timeout_milliseconds,
    restore_column_names,
)
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    import_driver,
    int_option,
    normalize_connection_options,
    option_or_env,
    redacted_error_details,
    require_missing_env,
    secret_value,
    session_time_zone,
    timeout_option,
)


@dataclass(frozen=True)
class AdbcProfile:
    engine: str
    connection_kind: str
    driver: str
    connection_options: tuple[str, ...]


POSTGRES_PROFILE = AdbcProfile(
    "postgres", "postgres_native", "adbc_driver_postgresql.dbapi", POSTGRES_CONNECTION_OPTIONS
)
SNOWFLAKE_PROFILE = AdbcProfile(
    "snowflake", "snowflake_adbc", "adbc_driver_manager.dbapi", SNOWFLAKE_ADBC_CONNECTION_OPTIONS
)


# Types the driver hands over as the bytes PostgreSQL sends, each with one exact text.
_NETWORK_TYPES = frozenset({"inet", "cidr", "macaddr", "macaddr8"})
_READ_AS_TEXT = (
    "Read it as text: in the column's model, add a derived column such as "
    "derived: {<name>: \"cast(<column>, 'varchar')\"}, and use that name."
)
# PostgreSQL's words for DISTINCT, GROUP BY or ORDER BY on a json column, SQLSTATE 42883.
_JSON_OPERATOR = re.compile(r"operator for type json\b")
_JSON_REFUSED = (
    "PostgreSQL cannot group, list or sort a column of its type json, which has no equality; "
    f"jsonb has one. {_READ_AS_TEXT}"
)
# Its words for AVG, a share or a number beside a money column: an operator, a function or a cast
# that does not exist, or two types of one CASE. Only the message's own line names types.
_MONEY_CODES = frozenset({"42883", "42846", "42804"})
_MONEY_OPERATOR = re.compile(r"\A[^\n]*\bmoney\b")
_MONEY_REFUSED = (
    "A column of PostgreSQL's type money cannot be averaged or divided here, or compared or "
    "combined with a number. Read it as a decimal: in the column's model, add a derived column "
    "such as derived: {<name>: \"cast(<column>, 'decimal(19,2)')\"}, with as many decimal places as the "
    "currency has, and use that name."
)

# Types whose values the driver returns as plain integers, so that a column of one looks like a
# column of numbers: money as a count of its currency's smallest unit, the upper half of oid as
# negative numbers, regproc as its function's number. Each by its own number in pg_type.
_MONEY, _OID, _REGPROC = "790", "26", "24"
# Those types and every domain over one, each beside the type it is at bottom.
_INTEGER_TYPES = f"""WITH RECURSIVE sr_integer_types(type, base) AS (
  SELECT oid, oid FROM pg_catalog.pg_type WHERE oid IN ({_MONEY}, {_OID}, {_REGPROC})
  UNION
  SELECT t.oid, b.base FROM pg_catalog.pg_type AS t JOIN sr_integer_types AS b
    ON t.typbasetype = b.type
)"""
# The tables and views that hold such a column, as one JSON text. The driver has read all of
# pg_attribute on the way in, so this adds little to a connection.
_INTEGER_TABLES = f"""({_INTEGER_TYPES}
SELECT json_agg(DISTINCT c.relname)::text
FROM pg_catalog.pg_attribute AS a JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
WHERE a.attnum > 0 AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND a.atttypid IN (SELECT type FROM sr_integer_types))"""


def _is_json(data_type: Any) -> bool:
    """The driver's mapping of json and jsonb: Arrow's JSON type over the value's own text."""
    return getattr(data_type, "extension_name", "") == "arrow.json" and (
        str(data_type.storage_type) == "string"
    )


def _export_type(data_type: Any) -> Any:
    """The Arrow type an exported file gives a column: text for one ``_postgres_value`` reads as
    its text, else the driver's own type."""
    if _is_json(data_type) or getattr(data_type, "type_name", "") in _NETWORK_TYPES:
        pa = import_driver(
            "pyarrow", extra="postgres", engine="postgres", connection_kind="postgres_native"
        )
        return pa.string()
    return data_type


def _postgres_type_name(data_type: Any) -> str:
    """How a refusal names a type: PostgreSQL's own name where the driver passes it on."""
    if getattr(data_type, "vendor_name", "") == "PostgreSQL":
        if data_type.type_name.startswith("unnamed<"):  # with its number, as a range's is
            return "a PostgreSQL type the driver has no name for"
        return f"the PostgreSQL type {data_type.type_name}"
    if str(data_type).startswith(("list<", "large_list<", "fixed_size_list<")):
        return "a PostgreSQL array type"
    if str(data_type).startswith("struct<"):
        return "a PostgreSQL composite type"
    return f"a PostgreSQL type the driver maps to Arrow {data_type}"


def _named_in(tables: str | None) -> re.Pattern[str]:
    """What finds a name of the JSON list in a statement's text. It may find one that is no table
    there (a column, a comment), and never misses one."""
    names = "|".join(re.escape(name.replace('"', '""')) for name in json.loads(tables or "[]"))
    return re.compile(rf"(?<!\w)(?:{names})(?!\w)" if names else r"(?!)", re.IGNORECASE)


def _check_postgres_result_types(schema: Any, names: Mapping[str, str] | None = None) -> None:
    """Allow only exact scalar mappings, before reading even null or empty results. `names`
    maps a column's name in the statement to the one the call wrote, where they differ."""
    if not len(schema):
        return
    pa = import_driver(
        "pyarrow", extra="postgres", engine="postgres", connection_kind="postgres_native"
    )
    for field in schema:
        data_type = field.type
        numeric = (
            isinstance(data_type, pa.OpaqueType)
            and data_type.type_name == "numeric"
            and data_type.vendor_name == "PostgreSQL"
            and data_type.storage_type == pa.string()
        )
        # The driver hands these over as raw bytes (``_postgres_value`` reads them back).
        raw = (
            isinstance(data_type, pa.OpaqueType)
            and (data_type.type_name == "uuid" or data_type.type_name in _NETWORK_TYPES)
            and data_type.vendor_name == "PostgreSQL"
            and data_type.storage_type == pa.binary()
        )
        if (
            numeric
            or raw
            or _is_json(data_type)
            or pa.types.is_integer(data_type)
            or pa.types.is_decimal(data_type)
            or pa.types.is_float32(data_type)
            or pa.types.is_float64(data_type)
            or pa.types.is_string(data_type)
            or pa.types.is_boolean(data_type)
            or pa.types.is_date32(data_type)
            or data_type == pa.time64("us")
            or data_type == pa.binary()
            or (pa.types.is_timestamp(data_type) and data_type.unit == "us")
            or data_type == pa.month_day_nano_interval()
            or pa.types.is_null(data_type)
        ):
            continue
        column = (names or {}).get(field.name, field.name)
        raise SemanticLayerError(
            "RESULT_TYPE_UNSUPPORTED",
            f"Column {column!r} has {_postgres_type_name(data_type)}, which a result cannot "
            f"hold. {_READ_AS_TEXT}",
            details={"column": column, "type": str(data_type)},
        )


def _check_postgres_result_values(batch: Any, schema: Any) -> None:
    """Refuse clocks that Arrow would wrap during Python conversion."""
    if not len(schema):
        return
    pa = import_driver(
        "pyarrow", extra="postgres", engine="postgres", connection_kind="postgres_native"
    )
    for index, field in enumerate(schema):
        if field.type == pa.time64("us"):
            # Inspect the raw microseconds before to_pylist loses 24:00:00.
            for value in batch.column(index).cast(pa.int64()).to_pylist():
                if value is not None and not 0 <= value < 86_400_000_000:
                    raise SemanticLayerError(
                        "RESULT_TYPE_UNSUPPORTED",
                        "A Postgres result time cannot be represented as an exact Python time.",
                        details={"column": field.name, "type": str(field.type)},
                    )


def _network_text(value: bytes, type_name: str) -> str:
    """The text PostgreSQL casts an inet, cidr, macaddr or macaddr8 to, from the bytes it sends: a
    MAC address as it is; an address as family, prefix length, whether a cidr, size, address.

    The cast writes the prefix length of a single address too (`10.0.0.1/32`), where psql leaves
    it out of an inet. A search and a column cast to text read the cast, and `=` takes either."""
    if type_name == "macaddr" and len(value) == 6 or type_name == "macaddr8" and len(value) == 8:
        return value.hex(":")
    if type_name in ("inet", "cidr") and len(value) > 4:
        (family, bits, _, size), address = value[:4], value[4:]
        if len(address) == size and (family, size) in ((2, 4), (3, 16)) and bits <= size * 8:
            if size == 4:
                text = str(IPv4Address(address))
            # PostgreSQL writes an IPv4 address held in an IPv6 one with dots; Python may not.
            elif address[:12] == bytes(10) + b"\xff\xff":
                text = f"::ffff:{IPv4Address(address[12:])}"
            elif not any(address[:12]) and any(address[12:14]):
                text = f"::{IPv4Address(address[12:])}"
            else:
                text = str(IPv6Address(address))
            return f"{text}/{bits}"
    raise SemanticLayerError(
        "RESULT_VALUE_UNSUPPORTED",
        f"A Postgres result {type_name} is not in the form PostgreSQL sends one.",
    )


def _postgres_value(value: Any, data_type: Any, result_zone: tzinfo) -> Any:
    """Convert a driver value by its Arrow type, never by the text's appearance."""
    vendor_type = (
        getattr(data_type, "type_name", "")
        if getattr(data_type, "vendor_name", "") == "PostgreSQL"
        else ""
    )
    if value is not None and vendor_type == "numeric":
        return Decimal(value)
    if value == "\0":  # an empty "char", the one text PostgreSQL holds that has this character
        return ""
    if value is not None and vendor_type == "uuid":
        # A uuid's 16 bytes, read as the UUID DuckDB's driver returns: its text is the
        # lower-case hyphenated form, as a group, a listed value or a search match.
        if len(value) != 16:
            raise SemanticLayerError(
                "RESULT_VALUE_UNSUPPORTED",
                "A Postgres result uuid is not the 16 bytes of a UUID.",
            )
        return UUID(bytes=bytes(value))
    if value is not None and vendor_type in _NETWORK_TYPES:
        return _network_text(bytes(value), vendor_type)
    if value is not None and str(data_type) == "month_day_nano_interval":
        if value.nanoseconds % 1000 == 0:
            try:
                # Match DuckDB's driver duration: a month becomes 30 days.
                return timedelta(
                    days=value.months * 30 + value.days, microseconds=value.nanoseconds // 1000
                )
            except OverflowError:
                pass
        raise SemanticLayerError(
            "RESULT_VALUE_UNSUPPORTED",
            "A result interval cannot be represented as an exact Python timedelta.",
        )
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(result_zone)
    return value


def _integer_value(value: int | None, read_as: Any) -> Any:
    """The money or oid the driver returned as this integer (``AdbcAdapter._integer_columns``)."""
    if value is None:
        return None
    if hasattr(read_as, "scale"):
        return Decimal(value).scaleb(-read_as.scale)
    return value % 2**32


def _snowflake_temporal_batch(batch: Any) -> Any:
    """Convert nanosecond temporals exactly, or refuse before Python conversion."""
    pa = import_driver(
        "pyarrow", extra="snowflake-adbc", engine="snowflake", connection_kind="snowflake_adbc"
    )
    for index, field in enumerate(batch.schema):
        data_type = field.type
        if pa.types.is_timestamp(data_type) and data_type.unit == "ns":
            target = pa.timestamp("us", tz=data_type.tz)
        elif pa.types.is_time64(data_type) and data_type.unit == "ns":
            target = pa.time64("us")
        else:
            continue
        try:
            column = batch.column(index).cast(target, safe=True)
        except pa.ArrowInvalid as exc:
            raise SemanticLayerError(
                "RESULT_VALUE_UNSUPPORTED",
                "A Snowflake result timestamp or time cannot be represented at exact microsecond precision.",
                details={"column": field.name, "type": str(data_type)},
            ) from exc
        batch = batch.set_column(index, field.with_type(target), column)
    return batch


def _record_batches(cursor: Any) -> Any:
    """The cursor's batches, from the driver's reader rather than the pyarrow one inside it that
    ``fetch_record_batch`` gives: only the driver's raises an error met between rows with the
    warehouse's code. Where a driver holds none, pyarrow's, whose errors have no code."""
    reader = cursor.fetch_record_batch()
    own = getattr(getattr(cursor, "_results", None), "reader", None)
    return own if getattr(own, "_reader", None) is reader else reader


# How far above a statement's own time PostgreSQL's `statement_timeout` may stay. The server's
# timeout stops a statement only when the watchdog's cancel does not reach it; half a second is
# within the second the engine then still waits.
_TIMEOUT_SLACK_MS = 500


class AdbcAdapter(WarehouseAdapter):
    engine = POSTGRES_PROFILE.engine
    connection_kind = POSTGRES_PROFILE.connection_kind
    supports_parameters = True
    supports_statement_timeout = True

    def __init__(
        self, options: dict[str, Any] | None = None, *, profile: AdbcProfile = POSTGRES_PROFILE
    ) -> None:
        if profile not in (POSTGRES_PROFILE, SNOWFLAKE_PROFILE):
            raise SemanticLayerError("INVALID_CONFIG", "Unsupported ADBC warehouse profile")
        self.profile = profile
        self.engine = profile.engine
        self.connection_kind = profile.connection_kind
        self.options = normalize_connection_options(
            self.engine, self.connection_kind, options or {}, profile.connection_options
        )
        self._conn: Any = None
        self._lock = threading.RLock()
        self._always: dict[str, str] = {}  # settings of every statement of `one_call`
        self._sent: dict[str, str] = {}  # what `_settle` has set in the session
        self._own_zone = ""  # the zone the session opened in, once a statement needed it
        self._integer_tables: re.Pattern[str] | None = None  # PostgreSQL's, once it was asked

    def _int_option(self, name: str, default: int) -> int:
        return int_option(
            self.options, name, default, engine=self.engine, connection_kind=self.connection_kind
        )

    def _connect_uri(self) -> str:
        missing: list[str] = []
        values = {name: option_or_env(self.options, name, missing) for name in ("host", "user")}
        values["password"] = secret_value(
            "password",
            self.options.get("password_env", ""),
            self.options.get("password_file", ""),
            missing,
            engine=self.engine,
            connection_kind=self.connection_kind,
        )
        require_missing_env(missing, engine=self.engine, connection_kind=self.connection_kind)
        connect_timeout = timeout_option(
            self.options,
            "connect_timeout_seconds",
            DEFAULT_CONNECT_TIMEOUT_SECONDS,
            engine=self.engine,
            connection_kind=self.connection_kind,
        )
        read_timeout = timeout_option(
            self.options,
            "read_timeout_seconds",
            max(DEFAULT_READ_TIMEOUT_SECONDS, self._int_option("statement_timeout_seconds", 0) + 5),
            engine=self.engine,
            connection_kind=self.connection_kind,
        )
        # libpq has no socket read deadline. Keepalives detect lost peers;
        # only an explicitly configured statement_timeout bounds healthy queries.
        values.update(
            port=str(self._int_option("port", 5432)),
            connect_timeout=str(connect_timeout),
            keepalives="1",
            keepalives_idle=str(read_timeout),
            keepalives_interval="1",
            keepalives_count="1",
        )
        # With hostaddr, libpq dials that address and never resolves host, which still
        # names the server for TLS (SNI and the verify-full certificate check).
        # Every dial, reconnects included, builds its string here.
        for option, key in (
            ("hostaddr", "hostaddr"),
            ("database", "dbname"),
            ("sslmode", "sslmode"),
        ):
            if self.options.get(option):
                values[key] = self.options[option]
        # libpq keyword values: quotes and backslashes are escaped, not SQL.
        return " ".join(
            key + "='" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
            for key, value in values.items()
            if value
        )

    def _snowflake_connect_options(self) -> dict[str, str]:
        errors = snowflake_adbc_connect_errors(self.options)
        if errors:
            raise SemanticLayerError("INVALID_CONFIG", "; ".join(errors))
        missing: list[str] = []
        options = {
            "adbc.snowflake.sql.account": option_or_env(self.options, "account", missing),
            "username": option_or_env(self.options, "user", missing),
        }
        for name, key in (
            ("password", "password"),
            ("private_key", "adbc.snowflake.sql.client_option.jwt_private_key_pkcs8_value"),
            (
                "private_key_passphrase",
                "adbc.snowflake.sql.client_option.jwt_private_key_pkcs8_password",
            ),
        ):
            value = secret_value(
                name,
                self.options.get(f"{name}_env", ""),
                self.options.get(f"{name}_file", ""),
                missing,
                engine=self.engine,
                connection_kind=self.connection_kind,
                strip_file_whitespace=name != "private_key_passphrase",
            )
            if value:
                options[key] = value
        require_missing_env(missing, engine=self.engine, connection_kind=self.connection_kind)
        has_key = "adbc.snowflake.sql.client_option.jwt_private_key_pkcs8_value" in options
        if (
            not options["adbc.snowflake.sql.account"]
            or not options["username"]
            or has_key == ("password" in options)
            or (self.options.get("private_key_passphrase_env") and not has_key)
        ):
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "Snowflake ADBC requires account, user and exactly one password or PKCS #8 key",
            )
        options["adbc.snowflake.sql.auth_type"] = "auth_jwt" if has_key else "auth_snowflake"
        for name, key in (
            ("database", "db"),
            ("schema", "schema"),
            ("warehouse", "warehouse"),
            ("role", "role"),
        ):
            if self.options.get(name):
                options[f"adbc.snowflake.sql.{key}"] = self.options[name]
        precision = self.options.get("use_high_precision", "true").lower()
        if precision not in ("true", "false"):
            raise SemanticLayerError("INVALID_CONFIG", "use_high_precision must be true or false")
        options["adbc.snowflake.sql.client_option.use_high_precision"] = precision
        options["adbc.snowflake.sql.client_option.max_timestamp_precision"] = (
            "nanoseconds_error_on_overflow"
        )
        return options

    def _connection(self) -> Any:
        if self._conn is not None:
            return self._conn
        snowflake = self.profile == SNOWFLAKE_PROFILE
        credentials = self._snowflake_connect_options() if snowflake else None
        driver = import_driver(
            self.profile.driver,
            extra="snowflake-adbc" if snowflake else "postgres",
            engine=self.engine,
            connection_kind=self.connection_kind,
        )
        conn = (
            driver.connect(
                # Native code selection belongs to the operator, never package options.
                driver=os.environ.get("SR_SNOWFLAKE_ADBC_DRIVER_PATH") or "snowflake",
                db_kwargs=credentials,
                autocommit=True,
            )
            if snowflake
            else driver.connect(self._connect_uri(), autocommit=True)
        )
        try:
            with conn.cursor() as cursor:
                if snowflake:
                    settings = [f"{key} = {n}" for key, n in SNOWFLAKE_WEEK_START.items()]
                    if self.options.get("query_tag"):
                        tag = backslash_escaped_string_literal(self.options["query_tag"])
                        settings.append(f"QUERY_TAG = {tag}")
                    cursor.execute("ALTER SESSION SET " + " ".join(settings))
                elif self.options.get("schema"):
                    schema = '"' + self.options["schema"].replace('"', '""') + '"'
                    cursor.execute("SELECT set_config('search_path', $1, false)", (schema,))
            self._conn = conn
        except Exception:
            conn.close()
            raise
        return conn

    def _session_settings(self, cursor: Any) -> tuple[str, str]:
        if self.profile == SNOWFLAKE_PROFILE:
            cursor.execute("SHOW PARAMETERS LIKE 'TIMEZONE' IN SESSION")
            zone = cursor.fetchone()[1]
            cursor.execute("SHOW PARAMETERS LIKE 'STATEMENT_TIMEOUT_IN_SECONDS' IN SESSION")
            return zone, cursor.fetchone()[1]
        cursor.execute("SELECT current_setting('TimeZone'), current_setting('statement_timeout')")
        zone, timeout = cursor.fetchone()
        return zone, timeout

    def _set_timeout(self, cursor: Any, timeout: str) -> None:
        if self.profile == SNOWFLAKE_PROFILE:
            cursor.execute(f"ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = {int(timeout)}")
        else:
            cursor.execute("SELECT set_config('statement_timeout', $1, false)", (timeout,))

    def _set_zone(self, cursor: Any, zone: str) -> None:
        if self.profile == SNOWFLAKE_PROFILE:
            cursor.execute("ALTER SESSION SET TIMEZONE = " + backslash_escaped_string_literal(zone))
        else:
            cursor.execute("SELECT set_config('TimeZone', $1, false)", (zone,))

    def _settle(self, cursor: Any, zone: str, timeout: int) -> str:
        """Give the session of `one_call` this statement's zone and timeout ("" and 0 are the
        session's own), sending only what differs from the statement before; return the zone.

        The time a call has left shrinks with every statement. PostgreSQL counts it in
        milliseconds, so a timeout already sent stays while it is at most `_TIMEOUT_SLACK_MS`
        above the statement's own, at which the watchdog cancels the statement either way."""
        snowflake = self.profile == SNOWFLAKE_PROFILE
        limit = "STATEMENT_TIMEOUT_IN_SECONDS" if snowflake else "statement_timeout"
        kept = int(self._sent.get(limit, 0))
        if snowflake:
            timeout = (timeout + 999) // 1000
        elif 0 < timeout <= kept <= timeout + _TIMEOUT_SLACK_MS:
            timeout = kept
        wanted = dict(self._always)
        if zone:
            wanted["TIMEZONE"] = backslash_escaped_string_literal(zone) if snowflake else zone
        if timeout:
            wanted[limit] = str(timeout)
        changed = {name: value for name, value in wanted.items() if self._sent.get(name) != value}
        dropped = [name for name in self._sent if name not in wanted]
        if snowflake:
            if changed:
                texts = [f"{name} = {value}" for name, value in changed.items()]
                cursor.execute("ALTER SESSION SET " + " ".join(texts))
            if dropped:
                cursor.execute("ALTER SESSION UNSET " + ", ".join(dropped))
        elif changed or dropped or self._integer_tables is None:
            texts = [f"set_config('{name}', ${n}, false)" for n, name in enumerate(changed, 1)]
            texts += [f"set_config('{name}', NULL, false)" for name in dropped]  # its default
            if self._integer_tables is None:  # asked once, on the way
                texts.append(_INTEGER_TABLES)
            cursor.execute("SELECT " + ", ".join(texts), tuple(changed.values()) or None)
            if self._integer_tables is None:
                self._integer_tables = _named_in(cursor.fetchone()[-1])
        self._sent = wanted
        if not zone and not self._own_zone:
            self._own_zone = self._session_settings(cursor)[0]
        return zone or self._own_zone

    def _integer_columns(self, cursor: Any, sql: str, values: Sequence[Any]) -> dict[str, Any]:
        """The columns of a statement's result that the driver would return as plain integers and
        that are not, each with the Arrow type its values are to be read as.

        Only a statement that names a table with such a column is asked about, once more: the
        server says what types the statement's columns have and how many of the smallest unit one
        of the currency is (`lc_monetary` decides), without running it.

        `_settle` has the names for `one_call`, whose transaction holds one snapshot. In a session
        that goes on, a table can be made between two statements, so each asks for them again."""
        if not self.one_call or self._integer_tables is None:
            cursor.execute(f"SELECT {_INTEGER_TABLES}")
            self._integer_tables = _named_in(cursor.fetchone()[0])
        if not self._integer_tables.search(sql):
            return {}
        pa = import_driver(
            "pyarrow", extra="postgres", engine="postgres", connection_kind="postgres_native"
        )
        fields = cursor.adbc_execute_schema(sql, values or None)
        names = [f.name for f in fields if f.type in (pa.int64(), pa.int32())]
        if not names:
            return {}
        bases = "".join(
            f""",
  (SELECT base::text FROM sr_integer_types WHERE type = pg_typeof(t."{name.replace('"', '""')}"))"""
            for name in names
        )
        cursor.execute(
            f"{_INTEGER_TYPES}\nSELECT 1::integer::money{bases}\n"
            f"FROM (VALUES (1)) AS one LEFT JOIN (\n{sql}\n) AS t ON false",
            values or None,
        )
        unit, *found = cursor.fetchone()
        read_as = {
            _MONEY: pa.decimal128(19, len(str(unit)) - 1),
            _OID: pa.uint32(),
            _REGPROC: pa.opaque(pa.int32(), "regproc", "PostgreSQL"),  # refused by its name
        }
        return {n: read_as[base] for n, base in zip(names, found, strict=True) if base is not None}

    def _recovered(self, fault: Exception) -> bool:
        """Whether the session is as it was before the statement that raised ``fault``, so the
        next one may use it. Here never: the statement's settings are still in it."""
        return False

    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.query_prepared(
            dialect_for_warehouse(self.engine).prepare_query(sql), limits=limits
        )

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        values = checked_bound_values(prepared, parameters)
        snowflake = self.profile == SNOWFLAKE_PROFILE
        if snowflake:
            check_snowflake_parameters(prepared)
        else:
            check_postgres_parameters(prepared)
        stopped = threading.Event()  # the watchdog asked the server to end the statement
        with self._lock:
            try:
                conn = self._connection()
                timeout = _limit_timeout_milliseconds(limits) or max(
                    0, self._int_option("statement_timeout_seconds", 0) * 1000
                )
                with conn.cursor() as cursor:
                    zone = session_time_zone(limits)
                    if self.one_call:
                        zone = self._settle(cursor, zone, timeout)
                    else:
                        original_zone, original_timeout = self._session_settings(cursor)
                        zone = zone or original_zone
                        if timeout:
                            self._set_timeout(
                                cursor, str((timeout + 999) // 1000 if snowflake else timeout)
                            )
                        if zone != original_zone:
                            self._set_zone(cursor, zone)
                    finished = threading.Event()
                    cancel_errors: list[Exception] = []

                    def cancel() -> None:
                        if not finished.is_set():
                            stopped.set()
                            try:
                                cursor.adbc_cancel()
                            except Exception as exc:
                                cancel_errors.append(exc)

                    watchdog = threading.Timer(timeout / 1000, cancel) if timeout else None
                    if watchdog:
                        watchdog.daemon = True
                        watchdog.start()
                    try:
                        if not snowflake:
                            cursor.adbc_statement.set_options(
                                **{"adbc.postgresql.batch_size_hint_bytes": "65536"}
                            )
                        # Prepared SQL is immutable here. Values go only to Arrow binding.
                        integers = (
                            {} if snowflake else self._integer_columns(cursor, prepared.sql, values)
                        )
                        cursor.execute(prepared.sql, values or None)
                        rows = self._rows(
                            cursor,
                            limits,
                            zone,
                            profile=self.profile,
                            names=dict(prepared.column_mapping),
                            integers=integers,
                        )
                    finally:
                        finished.set()
                        if watchdog:
                            watchdog.cancel()
                            watchdog.join()
                    if cancel_errors:
                        raise cancel_errors[0]
                    if not self.one_call:
                        if timeout:
                            self._set_timeout(cursor, original_timeout)
                        if zone != original_zone:
                            self._set_zone(cursor, original_zone)
                return restore_column_names(rows, prepared)
            except Exception as exc:
                # A cancelled COPY or failed reset must never leave a session reusable, and a
                # cancel can still reach the server after the statement it was meant for.
                if stopped.is_set() or not self._recovered(exc):
                    with suppress(Exception):
                        self.close()
                if isinstance(exc, SemanticLayerError):
                    raise
                if getattr(exc, "sqlstate", None) == "42883" and _JSON_OPERATOR.search(str(exc)):
                    raise SemanticLayerError("RESULT_TYPE_UNSUPPORTED", _JSON_REFUSED) from None
                if getattr(exc, "sqlstate", None) in _MONEY_CODES and _MONEY_OPERATOR.search(
                    str(exc)
                ):
                    raise SemanticLayerError("RESULT_TYPE_UNSUPPORTED", _MONEY_REFUSED) from None
                raise query_execution_error(
                    redacted_error_details(self.engine, self.connection_kind, self.options)
                ) from exc

    @staticmethod
    def _rows(
        cursor: Any,
        limits: dict[str, Any] | None,
        zone: str,
        *,
        profile: AdbcProfile = POSTGRES_PROFILE,
        names: Mapping[str, str] | None = None,
        integers: Mapping[str, Any] | None = None,
    ) -> QueryRows:
        cap = _limit_max_rows(limits)
        result_zone: tzinfo
        try:
            result_zone = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            result_zone = UTC
        rows: list[dict[str, Any]] = []
        integers = integers or {}
        with _record_batches(cursor) as reader:
            fields = [
                f.with_type(integers[f.name]) if f.name in integers else f for f in reader.schema
            ]
            if profile == POSTGRES_PROFILE:
                _check_postgres_result_types(fields, names)
            data_types = {field.name: field.type for field in fields}
            sink = (limits or {}).get("export_sink")
            if sink:
                sink.describe((field.name, _export_type(field.type)) for field in fields)
            for batch in reader:
                if cap is not None:
                    batch = batch.slice(0, max(0, cap + 1 - len(rows)))
                for start in range(
                    0, batch.num_rows, sink.chunk_size if sink else max(batch.num_rows, 1)
                ):
                    part = batch.slice(start, sink.chunk_size) if sink else batch
                    if profile == POSTGRES_PROFILE:
                        _check_postgres_result_values(part, reader.schema)
                    elif profile == SNOWFLAKE_PROFILE and data_types:
                        part = _snowflake_temporal_batch(part)
                    for row in part.to_pylist():
                        for key, value in row.items():
                            if key in integers:
                                row[key] = _integer_value(value, integers[key])
                            elif profile == POSTGRES_PROFILE:
                                row[key] = _postgres_value(value, data_types.get(key), result_zone)
                            elif isinstance(value, datetime) and value.tzinfo is not None:
                                row[key] = value.astimezone(result_zone)
                        rows.append(row)
                    if sink:
                        sink.write([tuple(row.values()) for row in rows])
                        rows.clear()
                if cap is not None and len(rows) > cap:
                    break
        truncated = cap is not None and len(rows) > cap
        return QueryRows(rows[:cap] if truncated else rows, truncated=truncated)

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            self._sent, self._own_zone, self._integer_tables = {}, "", None
            if conn is not None:
                conn.close()
