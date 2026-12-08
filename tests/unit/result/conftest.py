"""Inputs for the tests of boundary 5, the typed result and render_text.

- A reply for a caller whose view has `sees_sql: false` lists all six table-naming fields as
  `withheld_from_caller`, whatever its verdict.

Each fixture returns a fresh deep copy of plain JSON, so a test may change it."""

from __future__ import annotations

import copy
import json

import pytest

NOW = "2026-12-06T00:00:00Z"  # stand-in for "<now>"
SQL = "<compiled SQL>"

# ----------------------------------------------------------------
REPLY_6_1 = r"""
{"verdict": "defined", "reason": null,
 "message": "every name in the query is one governed definition", "subject": null,
 "computed": "emails_sent by account.plan", "package": "pigeon", "revision": "<revision>",
 "columns": [
   {"name": "account.plan", "kind": "group", "type": "string"},
   {"name": "emails_sent", "kind": "value", "basis": "defined", "definition": "emails_sent",
    "type": "integer", "unit": null, "clock": "sent_at", "computed_over": "window", "per": null,
    "may_be_added_up": {"across_groups": true, "across_periods": null},
    "total": 30185, "read_on": null, "marks": []}],
 "rows": [["agency", 3921], ["free", 149], ["pro", 19729], ["starter", 6386]],
 "rows_total": 4, "offset": 0, "limit": 50, "next_offset": null,
 "order": ["account.plan asc"],
 "column_summaries": {"account.plan": {"values": 4, "min": null, "max": null, "median": null},
                      "emails_sent": {"values": null, "min": 149, "max": 19729, "median": 5153.5}},
 "time": {"from": "2026-01", "to": "2026-03", "grain": null, "clock": null, "fill": null,
          "first_day": "2026-01-01", "last_day": "2026-03-31", "timezone": "UTC",
          "now": "<now>", "data_through": "2026-06-30",
          "partial_periods": [],
          "empty_periods": {"fill": "none", "set_by": "package", "omitted": null, "filled": null},
          "measures": [{"measure": "emails_sent", "clock": "sent_at", "clock_set_by": "only_clock",
                        "window_applied": true, "data_through": "2026-06-30",
                        "data_through_from": "last_row", "moments": []}]},
 "for": [],
 "unmatched": [
   {"measure": "emails_sent", "step": "user", "case": "blank_key", "rows": 0, "keys": null,
    "filter": null, "period": null, "day": null, "of": null, "gaps": null},
   {"measure": "emails_sent", "step": "user", "case": "no_member", "rows": 0, "keys": 0,
    "filter": null, "period": null, "day": null, "of": null, "gaps": null},
   {"measure": "emails_sent", "step": "user.account", "case": "blank_key", "rows": 0, "keys": null,
    "filter": null, "period": null, "day": null, "of": null, "gaps": null},
   {"measure": "emails_sent", "step": "user.account", "case": "no_member", "rows": 0, "keys": 0,
    "filter": null, "period": null, "day": null, "of": null, "gaps": null},
   {"measure": "emails_sent", "step": "sent_at", "case": "blank_clock", "rows": 0, "keys": null,
    "filter": null, "period": null, "day": null, "of": null, "gaps": null}],
 "routing": [{"measure": "emails_sent", "entity": "account", "asked_by": "account.plan",
              "used": "user.account", "chosen_by": "package_route",
              "ways": [{"send": "user.account.plan", "chain": ["user", "account"], "steps": ["own key", "many to one"]},
                       {"send": "campaign.account.plan", "chain": ["campaign", "account"], "steps": ["own key", "many to one"]}],
              "by_name": [], "to_set_one": null}],
 "composed_columns": [], "options": [], "closest": [], "instead": [], "errors": [],
 "not_permitted": null, "warehouse_error": null,
 "definitions_used": [{"name": "emails_sent", "kind": "measure", "expr": "count()", "internal": false, "business_owner": null, "technical_owner": null},
                      {"name": "user -> account", "kind": "link", "expr": null, "internal": false, "business_owner": null, "technical_owner": null}],
 "tables_read": {"pigeon.accounts": ["account_id", "plan"],
                 "pigeon.email_sends": ["sender_user_id", "sent_at"],
                 "pigeon.users": ["account_id", "user_id"]},
 "physical_lineage": {
   "account.plan": {"pigeon.accounts": ["account_id", "plan"],
                    "pigeon.email_sends": ["sender_user_id", "sent_at"],
                    "pigeon.users": ["account_id", "user_id"]},
   "emails_sent":  {"pigeon.accounts": ["account_id"],
                    "pigeon.email_sends": ["sender_user_id", "sent_at"],
                    "pigeon.users": ["account_id", "user_id"]}},
 "sql": "<compiled SQL>",
 "sql_also": "<one OtherStatement per other statement the call ran>",
 "caller_view": null,
 "dry_run": false, "null_reasons": {}}
"""

SQL_ALSO_6_1 = [{"for": "total", "sql": "SELECT ..."}, {"for": "data_through", "sql": "SELECT ..."}]

# The keys, in order: its 35 less `caveats`, so 34
TOP_KEYS = [
    "verdict",
    "reason",
    "message",
    "subject",
    "computed",
    "package",
    "revision",
    "columns",
    "rows",
    "rows_total",
    "offset",
    "limit",
    "next_offset",
    "order",
    "column_summaries",
    "time",
    "for",
    "unmatched",
    "routing",
    "composed_columns",
    "options",
    "closest",
    "instead",
    "errors",
    "not_permitted",
    "warehouse_error",
    "definitions_used",
    "tables_read",
    "physical_lineage",
    "sql",
    "sql_also",
    "caller_view",
    "dry_run",
    "null_reasons",
]

TABLE_KEYS_6_1 = ["pigeon.accounts", "pigeon.email_sends", "pigeon.users"]

WITHHELD = ["tables_read", "physical_lineage", "sql", "sql_also"]


def reply_6_1() -> dict:
    j = json.loads(REPLY_6_1)
    j["time"]["now"] = NOW
    j["sql_also"] = copy.deepcopy(SQL_ALSO_6_1)
    return j


def _refusal_base(j: dict) -> dict:
    """The fields a reply with no rows holds as null or empty."""
    j.update(
        {
            "rows": None,
            "rows_total": None,
            "next_offset": None,
            "column_summaries": None,
            "unmatched": None,
            "sql": None,
            "sql_also": [],
            "tables_read": None,
            "physical_lineage": None,
            "composed_columns": [],
        }
    )
    j["time"].update({"data_through": None, "partial_periods": None})
    for m in j["time"]["measures"]:
        m.update({"data_through": None, "data_through_from": None})
    return j


def reply_6_2() -> dict:
    j = reply_6_1()
    j.update(
        {
            "verdict": "composed",
            "message": "built in this query from governed definitions",
            "computed": "emails_sent, sending_accounts, emails_per_account by month",
            "columns": [
                {"name": "month", "kind": "time", "type": "date", "grain": "month"},
                {
                    "name": "emails_sent",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "emails_sent",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": True},
                    "total": 62030,
                    "read_on": None,
                    "marks": [],
                },
                {
                    "name": "sending_accounts",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "sending_accounts",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": False},
                    "total": 490,
                    "read_on": None,
                    "marks": [],
                },
                {
                    "name": "emails_per_account",
                    "kind": "value",
                    "basis": "composed",
                    "definition": None,
                    "type": "float",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": False},
                    "total": 126.591837,
                    "read_on": None,
                    "marks": [],
                },
            ],
            "rows": [
                ["2026-01-01", 9358, 357, 26.212885],
                ["2026-02-01", 9249, 362, 25.549724],
                ["2026-03-01", 11578, 356, 32.522472],
                ["2026-04-01", 10640, 361, 29.473684],
                ["2026-05-01", 11102, 341, 32.557185],
                ["2026-06-01", 10103, 347, 29.115274],
            ],
            "rows_total": 6,
            "order": ["month asc"],
            "column_summaries": None,  # stand-in: 6.2 does not draw them, and the page holds every row
            "unmatched": [],
            "routing": [
                {
                    "measure": "sending_accounts",
                    "entity": "account",
                    "asked_by": "inside sending_accounts",
                    "used": "user.account",
                    "chosen_by": "package_route",
                    "ways": [
                        {
                            "send": None,
                            "chain": ["user", "account"],
                            "steps": ["own key", "many to one"],
                        },
                        {
                            "send": None,
                            "chain": ["campaign", "account"],
                            "steps": ["own key", "many to one"],
                        },
                    ],
                    "by_name": [],
                    "to_set_one": None,
                }
            ],
            "composed_columns": [
                {
                    "name": "emails_per_account",
                    "expr": "emails_sent / sending_accounts",
                    "base_definitions": ["emails_sent", "sending_accounts"],
                    "same_as_metric": None,
                }
            ],
            "definitions_used": [
                {
                    "name": "emails_sent",
                    "kind": "measure",
                    "expr": "count()",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                },
                {
                    "name": "sending_accounts",
                    "kind": "measure",
                    "expr": "count_distinct(account)",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                },
                {
                    "name": "user -> account",
                    "kind": "link",
                    "expr": None,
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                },
            ],
        }
    )
    j["time"].update(
        {
            "from": "2026-01",
            "to": "2026-06",
            "grain": "month",
            "first_day": "2026-01-01",
            "last_day": "2026-06-30",
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": 0, "filled": 0},
        }
    )
    j["time"]["measures"].append(
        {
            "measure": "sending_accounts",
            "clock": "sent_at",
            "clock_set_by": "only_clock",
            "window_applied": True,
            "data_through": "2026-06-30",
            "data_through_from": "last_row",
            "moments": [],
        }
    )
    return j


def reply_6_3() -> dict:
    """Pigeon without its routes line, more_than_one_meaning."""
    j = _refusal_base(reply_6_1())
    j.update(
        {
            "verdict": "more_than_one_meaning",
            "reason": None,
            "message": "emails_sent reaches account two ways, and neither the package nor the query says which",
            "subject": "account.plan",
            "options": [
                {
                    "send": {"by": ["user.account.plan"]},
                    "means": "the plan of the sender's account",
                    "overlapping": False,
                },
                {
                    "send": {"by": ["campaign.account.plan"]},
                    "means": "the plan of the campaign's account",
                    "overlapping": False,
                },
            ],
            "routing": [
                {
                    "measure": "emails_sent",
                    "entity": "account",
                    "asked_by": "account.plan",
                    "used": None,
                    "chosen_by": None,
                    "ways": [
                        {
                            "send": "user.account.plan",
                            "chain": ["user", "account"],
                            "steps": ["own key", "many to one"],
                        },
                        {
                            "send": "campaign.account.plan",
                            "chain": ["campaign", "account"],
                            "steps": ["own key", "many to one"],
                        },
                    ],
                    "by_name": [],
                    "to_set_one": "graph.yml, under routes:  email_sends -> account: through user",
                }
            ],
            "definitions_used": [
                {
                    "name": "emails_sent",
                    "kind": "measure",
                    "expr": "count()",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
        }
    )
    return j


def reply_6_4() -> dict:
    """Accounts by user country, not_available, no_route."""
    j = _refusal_base(reply_6_1())
    j.update(
        {
            "verdict": "not_available",
            "reason": "no_route",
            "message": "an account reaches a user only by name; the package and the query do not say which",
            "subject": "user.country",
            "computed": "accounts by user.country",
            "columns": [],
            "order": [],
            "routing": [
                {
                    "measure": "accounts",
                    "entity": "user",
                    "asked_by": "user.country",
                    "used": None,
                    "chosen_by": None,
                    "ways": [],
                    "by_name": [
                        {"send": "owner.country", "kind": "role", "overlapping": False},
                        {"send": "billing.country", "kind": "role", "overlapping": False},
                        {"send": "any(user).country", "kind": "any", "overlapping": True},
                    ],
                    "to_set_one": "graph.yml, under routes:  accounts -> user: as owner",
                }
            ],
            "definitions_used": [
                {
                    "name": "accounts",
                    "kind": "measure",
                    "expr": "count()",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
        }
    )
    j["time"].update({"from": None, "to": None, "first_day": None, "last_day": None})
    j["time"]["measures"] = [
        {
            "measure": "accounts",
            "clock": None,
            "clock_set_by": None,
            "window_applied": None,
            "data_through": None,
            "data_through_from": None,
            "moments": [],
        }
    ]
    return j


def reply_6_5() -> dict:
    """The old end key, invalid_request. The call could not be read, so computed and time are null."""
    j = _refusal_base(reply_6_1())
    j.update(
        {
            "verdict": "invalid_request",
            "reason": None,
            "message": "the call could not be read",
            "subject": None,
            "computed": None,
            "columns": [],
            "order": [],
            "time": None,
            "routing": [],
            "definitions_used": [],
            "errors": [
                {
                    "at": "time.through",
                    "problem": "unknown key",
                    "fix": 'write "to"; both ends are included: "from": "2026-01", "to": "2026-06"',
                }
            ],
        }
    )
    return j


_FAILED_NULL_REASONS = {
    "rows": "failed",
    "rows_total": "failed",
    "next_offset": "failed",
    "column_summaries": "failed",
    "columns[].type": "failed",
    "columns[].total": "failed",
    "time.data_through": "failed",
    "time.partial_periods": "failed",
    "time.measures[].data_through": "failed",
    "time.measures[].data_through_from": "failed",
    "unmatched": "failed",
}


def reply_6_6(kind: str = "warehouse_error") -> dict:
    """The call of 6.1, and the warehouse returns an error (or the timeout)."""
    j = reply_6_1()
    j.update(
        {
            "verdict": "failed",
            "reason": None,
            "message": "the warehouse returned an error"
            if kind == "warehouse_error"
            else "the call ran past its time limit",
            "warehouse_error": {
                "kind": kind,
                "message": "<the warehouse's own text, unchanged>",
                "code": None,
            },
            "rows": None,
            "rows_total": None,
            "next_offset": None,
            "column_summaries": None,
            "unmatched": None,
            "null_reasons": dict(_FAILED_NULL_REASONS),
        }
    )
    j["columns"][0]["type"] = None
    j["columns"][1]["total"] = None
    j["time"].update({"data_through": None, "partial_periods": None})
    for m in j["time"]["measures"]:
        m.update({"data_through": None, "data_through_from": None})
    return j


_DRY_RUN_PATHS = [
    "rows",
    "rows_total",
    "next_offset",
    "column_summaries",
    "columns[].total",
    "time.data_through",
    "time.partial_periods",
    "time.measures[].data_through",
    "time.measures[].data_through_from",
    "time.empty_periods.omitted",
    "time.empty_periods.filled",
    "unmatched",
]


def reply_6_7() -> dict:
    """A dry run of emails_sent by month, January to June."""
    j = reply_6_1()
    j.update(
        {
            "computed": "emails_sent by month",
            "columns": [
                {"name": "month", "kind": "time", "type": "date", "grain": "month"},
                {
                    "name": "emails_sent",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "emails_sent",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": True},
                    "total": None,
                    "read_on": None,
                    "marks": [],
                },
            ],
            "rows": None,
            "rows_total": None,
            "next_offset": None,
            "column_summaries": None,
            "order": ["month asc"],
            "unmatched": None,
            "routing": [],
            "definitions_used": [
                {
                    "name": "emails_sent",
                    "kind": "measure",
                    "expr": "count()",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
            "tables_read": {"pigeon.email_sends": ["sent_at"]},
            "physical_lineage": {
                "month": {"pigeon.email_sends": ["sent_at"]},
                "emails_sent": {"pigeon.email_sends": ["sent_at"]},
            },
            # A dry run lists every statement a run could need, rows_total included
            "sql_also": [
                {"for": "rows_total", "sql": "SELECT ..."},
                {"for": "total", "sql": "SELECT ..."},
                {"for": "data_through", "sql": "SELECT ..."},
            ],
            "dry_run": True,
            "null_reasons": {p: "dry_run" for p in _DRY_RUN_PATHS},
        }
    )
    j["time"].update(
        {
            "from": "2026-01",
            "to": "2026-06",
            "grain": "month",
            "first_day": "2026-01-01",
            "last_day": "2026-06-30",
            "data_through": None,
            "partial_periods": None,
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": None, "filled": None},
        }
    )
    for m in j["time"]["measures"]:
        m.update({"data_through": None, "data_through_from": None})
    return j


def withheld(j: dict) -> dict:
    """The same reply for a caller whose view has sees_sql: false: the six table-naming fields null,
    with reason withheld_from_caller. Each of the six is listed whatever the verdict, a refusal that
    built no SQL included, and whether or not the reply holds a routing entry or a warehouse error,
    so the reply tells the caller nothing about whether SQL was built."""
    for k in WITHHELD:
        j[k] = None
        j["null_reasons"][k] = "withheld_from_caller"
    for r in j["routing"]:
        r["to_set_one"] = None
    j["null_reasons"]["routing[].to_set_one"] = "withheld_from_caller"
    if j["warehouse_error"] is not None:
        j["warehouse_error"]["message"] = None
    j["null_reasons"]["warehouse_error.message"] = "withheld_from_caller"
    j["caller_view"] = {"row_conditions_applied": [], "sees_sql": False}
    return j


def reply_paging() -> dict:
    """Paging (truth S9): emails sent January to June by account with account.account_name."""
    j = reply_6_1()
    j.update(
        {
            "computed": "emails_sent by account, account.account_name",
            "columns": [
                {"name": "account", "kind": "group", "type": "integer"},
                {"name": "account.account_name", "kind": "group", "type": "string"},
                {
                    "name": "emails_sent",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "emails_sent",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "window",
                    "per": None,
                    "may_be_added_up": {"across_groups": True, "across_periods": None},
                    "total": 62030,
                    "read_on": None,
                    "marks": [],
                },
            ],
            "rows": [[3, "Arctic Sparrow Co", 239], [4, "Cedar Otter Goods", 214]],
            "rows_total": 490,
            "offset": 0,
            "limit": 2,
            "next_offset": 2,
            "order": ["account asc", "account.account_name asc"],
            "column_summaries": {
                "account": {"values": 490, "min": 3, "max": 598, "median": None},
                "account.account_name": {"values": 490, "min": None, "max": None, "median": None},
                "emails_sent": {"values": None, "min": 1, "max": 1383, "median": 57.5},
            },
            "unmatched": [],
            "routing": [],  # stand-ins: 6.8 does not draw them
            "definitions_used": [
                {
                    "name": "emails_sent",
                    "kind": "measure",
                    "expr": "count()",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
        }
    )
    j["time"].update({"to": "2026-06", "last_day": "2026-06-30"})
    return j


_SUNDAYS = [
    "2026-01-11",
    "2026-01-18",
    "2026-01-25",
    "2026-02-01",
    "2026-02-08",
    "2026-02-15",
    "2026-02-22",
    "2026-03-01",
]
_MONDAYS = [
    "2026-01-05",
    "2026-01-12",
    "2026-01-19",
    "2026-01-26",
    "2026-02-02",
    "2026-02-09",
    "2026-02-16",
    "2026-02-23",
]
CLOSING_DAYS_6_8 = list(_SUNDAYS)


def reply_snapshot(dry_run: bool = False) -> dict:
    """A snapshot (truth S5a): credit_balance by week, 2026-01-05 to 2026-03-01. Each read_on day is
    the week's Sunday, row 3 lists them. keys 0 per week is the reader's run (every account had a
    row on each Sunday)."""
    j = reply_6_1()
    j.update(
        {
            "computed": "credit_balance by week",
            "columns": [
                {"name": "week", "kind": "time", "type": "date", "grain": "week"},
                {
                    "name": "credit_balance",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "credit_balance",
                    "type": "decimal",
                    "unit": "usd",
                    "clock": "balance_date",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": False},
                    "total": None,
                    "read_on": [
                        {"period": p, "day": d} for p, d in zip(_MONDAYS, _SUNDAYS, strict=False)
                    ],
                    "marks": ["snapshot"],
                },
            ],
            "rows": [["2026-01-05", "136863.53"]],
            "rows_total": 8,
            "offset": 0,
            "limit": 1,
            "next_offset": 1,
            "order": ["week asc"],
            "column_summaries": None,
            "routing": [],
            "unmatched": [
                {
                    "measure": "credit_balance",
                    "step": "account",
                    "case": "snapshot_missing",
                    "rows": None,
                    "keys": 0,
                    "filter": None,
                    "period": p,
                    "day": d,
                    "of": 600,
                    "gaps": "none",
                }
                for p, d in zip(_MONDAYS, _SUNDAYS, strict=False)
            ],
            "definitions_used": [
                {
                    "name": "credit_balance",
                    "kind": "measure",
                    "expr": "last(balance_usd) as usd",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
            "tables_read": {"pigeon.credit_balances_daily": ["balance_date", "balance_usd"]},
            "physical_lineage": {
                "week": {"pigeon.credit_balances_daily": ["balance_date"]},
                "credit_balance": {"pigeon.credit_balances_daily": ["balance_date", "balance_usd"]},
            },
        }
    )
    j["time"].update(
        {
            "from": "2026-01-05",
            "to": "2026-03-01",
            "grain": "week",
            "first_day": "2026-01-05",
            "last_day": "2026-03-01",
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": 0, "filled": 0},
        }
    )
    j["time"]["measures"] = [
        {
            "measure": "credit_balance",
            "clock": "balance_date",
            "clock_set_by": "only_clock",
            "window_applied": True,
            "data_through": "2026-06-30",
            "data_through_from": "last_row",
            "moments": [],
        }
    ]
    if dry_run:
        j.update(
            {
                "rows": None,
                "rows_total": None,
                "next_offset": None,
                "unmatched": None,
                "dry_run": True,
                "null_reasons": {p: "dry_run" for p in _DRY_RUN_PATHS},
            }
        )
        j["time"].update({"data_through": None, "partial_periods": None})
        j["time"]["empty_periods"].update({"omitted": None, "filled": None})
        j["time"]["measures"][0].update({"data_through": None, "data_through_from": None})
    return j


def reply_one_period(grain: str) -> tuple[dict, str, str]:
    """January to June 2026 is 62,030. Returns the reply, the period literal the text prints, and the
    value as printed with separators."""
    j = reply_6_7()
    value, literal, printed, frm, to, last = {
        "quarter": (30185, "2026-Q1", "30,185", "2026-Q1", "2026-Q1", "2026-03-31"),
        "year": (62030, "2026", "62,030", "2026-01", "2026-06", "2026-06-30"),
    }[grain]
    j.update(
        {
            "dry_run": False,
            "null_reasons": {},
            "computed": f"emails_sent by {grain}",
            "rows": [["2026-01-01", value]],
            "rows_total": 1,
            "next_offset": None,
            "order": [f"{grain} asc"],
            "unmatched": [],
            "column_summaries": None,
            "sql_also": [
                {"for": "total", "sql": "SELECT ..."},
                {"for": "data_through", "sql": "SELECT ..."},
            ],
        }
    )
    j["columns"][0].update({"name": grain, "grain": grain})
    j["columns"][1]["total"] = value
    j["time"].update(
        {
            "from": frm,
            "to": to,
            "grain": grain,
            "last_day": last,
            "data_through": "2026-06-30",
            "partial_periods": [],
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": 0, "filled": 0},
        }
    )
    j["time"]["measures"][0].update({"data_through": "2026-06-30", "data_through_from": "last_row"})
    return j, literal, printed


def reply_for_entry() -> dict:
    """emails_sent for account with sms_sent > 1, January 2026 by month (truth S4c: January 3,197; 133
    of 600 accounts pass in January)."""
    j = reply_6_7()
    j.update(
        {
            "dry_run": False,
            "null_reasons": {},
            "computed": "emails_sent by month",
            "rows": [["2026-01-01", 3197]],
            "rows_total": 1,
            "next_offset": None,
            "unmatched": [],
            "column_summaries": None,
            "for": [
                {
                    "entry": "account with sms_sent > 1",
                    "entity": "account",
                    "measure": "sms_sent",
                    "measure_where": None,
                    "comparison": "> 1",
                    "scope": "period",
                    "scope_text": "counted in each row's own month",
                    "clock": "sent_at",
                    "passing": [{"period": "2026-01-01", "entities": 133}],
                    "of": 600,
                }
            ],
        }
    )
    j["columns"][1]["total"] = 3197
    j["time"].update(
        {
            "from": "2026-01",
            "to": "2026-01",
            "last_day": "2026-01-31",
            "data_through": "2026-06-30",
            "partial_periods": [],
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": 0, "filled": 0},
        }
    )
    j["time"]["measures"][0].update({"data_through": "2026-06-30", "data_through_from": "last_row"})
    return j


def reply_orphans() -> dict:
    """emails_sent by account.region on Pigeon with orphans. Rows APAC 25,569; EU 38,030; NA 56,408.
    The call has no window. The total is the sum of the rows (it equals the sum when both axes may
    be added up, or do not apply, and there is no having)."""
    j = reply_6_1()
    j.update(
        {
            "computed": "emails_sent by account.region",
            "columns": [
                {"name": "account.region", "kind": "group", "type": "string"},
                {
                    "name": "emails_sent",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "emails_sent",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "window",
                    "per": None,
                    "may_be_added_up": {"across_groups": True, "across_periods": None},
                    "total": 25569 + 38030 + 56408 + 127,
                    "read_on": None,
                    "marks": [],
                },
            ],
            "rows": [["APAC", 25569], ["EU", 38030], ["NA", 56408], [None, 127]],
            "rows_total": 4,
            "order": ["account.region asc"],
            "column_summaries": None,
            "unmatched": [
                {
                    "measure": "emails_sent",
                    "step": "user",
                    "case": "no_member",
                    "rows": 7,
                    "keys": 1,
                    "filter": None,
                    "period": None,
                    "day": None,
                    "of": None,
                    "gaps": None,
                },
                {
                    "measure": "emails_sent",
                    "step": "user",
                    "case": "blank_key",
                    "rows": 0,
                    "keys": None,
                    "filter": None,
                    "period": None,
                    "day": None,
                    "of": None,
                    "gaps": None,
                },
                {
                    "measure": "emails_sent",
                    "step": "user.account",
                    "case": "no_member",
                    "rows": 120,
                    "keys": 2,
                    "filter": None,
                    "period": None,
                    "day": None,
                    "of": None,
                    "gaps": None,
                },
                {
                    "measure": "emails_sent",
                    "step": "user.account",
                    "case": "blank_key",
                    "rows": 0,
                    "keys": None,
                    "filter": None,
                    "period": None,
                    "day": None,
                    "of": None,
                    "gaps": None,
                },
            ],
        }
    )
    j["routing"][0]["asked_by"] = "account.region"
    j["routing"][0]["ways"] = [
        {
            "send": "user.account.region",
            "chain": ["user", "account"],
            "steps": ["own key", "many to one"],
        },
        {
            "send": "campaign.account.region",
            "chain": ["campaign", "account"],
            "steps": ["own key", "many to one"],
        },
    ]
    j["time"].update(
        {
            "from": None,
            "to": None,
            "first_day": None,
            "last_day": None,
            "data_through": None,
            "partial_periods": None,
        }
    )
    j["time"]["measures"][0].update(
        {"window_applied": None, "data_through": None, "data_through_from": None}
    )
    return j


def reply_moments() -> dict:
    j = reply_6_1()
    j["time"]["measures"][0]["moments"] = [
        {
            "reads": "account.plan",
            "moment": "row_time",
            "clock": "sent_at",
            "text": "as of each row's sent_at",
        }
    ]
    return j


def reply_empty_periods(fill: str = "none") -> dict:
    """With fill off, 20 rows and 11 periods left out; with "fill": "zero" in the call, 31 rows and 11
    periods filled. The 20 days hold 44 emails. The call filters on account.plan, so the routing,
    the definitions and the tables read are 6.1's. `unmatched` is a stand-in too."""
    j = reply_6_1()
    rows_total = 20 if fill == "none" else 31
    j.update(
        {
            "computed": "emails_sent by day",
            "columns": [
                {"name": "day", "kind": "time", "type": "date", "grain": "day"},
                {
                    "name": "emails_sent",
                    "kind": "value",
                    "basis": "defined",
                    "definition": "emails_sent",
                    "type": "integer",
                    "unit": None,
                    "clock": "sent_at",
                    "computed_over": "period",
                    "per": None,
                    "may_be_added_up": {"across_groups": None, "across_periods": True},
                    "total": 44,
                    "read_on": None,
                    "marks": [],
                },
            ],
            "rows": [["2026-01-02", 1]],
            "rows_total": rows_total,
            "offset": 0,
            "limit": 1,
            "next_offset": 1,
            "order": ["day asc"],
            "column_summaries": None,
            "unmatched": [],
        }
    )
    j["time"].update(
        {
            "from": "2026-01-01",
            "to": "2026-01-31",
            "grain": "day",
            "fill": None if fill == "none" else "zero",
            "first_day": "2026-01-01",
            "last_day": "2026-01-31",
            "empty_periods": {"fill": "none", "set_by": "package", "omitted": 11, "filled": 0}
            if fill == "none"
            else {"fill": "zero", "set_by": "call", "omitted": 0, "filled": 11},
        }
    )
    return j


def reply_not_defined() -> dict:
    """Closest holds emails_sent = count(). Nothing was read, so no measure is in time."""
    j = _refusal_base(reply_6_1())
    j.update(
        {
            "verdict": "not_available",
            "reason": "not_defined",
            "message": "A query can combine defined names. It cannot read a column directly.",
            "subject": "hours_to_first_email",
            "computed": "hours_to_first_email",
            "columns": [],
            "order": [],
            "routing": [],
            "definitions_used": [],
            "closest": [{"name": "emails_sent", "kind": "measure", "expr": "count()"}],
        }
    )
    j["time"].update({"from": None, "to": None, "first_day": None, "last_day": None})
    j["time"]["measures"] = []
    return j


def reply_not_permitted() -> dict:
    """The view sees SQL; nothing compiled, so no condition restricted a table read
    (row_conditions_applied empty)."""
    j = _refusal_base(reply_6_1())
    j.update(
        {
            "verdict": "not_available",
            "reason": "not_permitted",
            "message": "sms_cost cannot be answered under your row condition on user: its rows have no plain way to user.",
            "subject": "sms_cost",
            "computed": "sms_cost",
            "columns": [],
            "order": [],
            "routing": [],
            "definitions_used": [
                {
                    "name": "sms_cost",
                    "kind": "measure",
                    "expr": "sum(cost_usd) as usd",
                    "internal": False,
                    "business_owner": None,
                    "technical_owner": None,
                }
            ],
            "not_permitted": {
                "cause": "cannot_reach",
                "entity": "user",
                "names": ["sms_cost"],
                "fix": "Ask about a measure whose rows reach user (the catalog lists them), or ask "
                "the package author to link the model that holds sms_cost to user, or to "
                "mark it shared: true if it holds no user's rows.",
            },
            "caller_view": {"row_conditions_applied": [], "sees_sql": True},
        }
    )
    j["time"].update({"from": None, "to": None, "first_day": None, "last_day": None})
    j["time"]["measures"] = []
    return j


QUERY_REPLIES = {
    "6.1 defined": reply_6_1,
    "6.2 composed": reply_6_2,
    "6.3 more_than_one_meaning": reply_6_3,
    "6.4 not_available no_route": reply_6_4,
    "6.5 invalid_request": reply_6_5,
    "6.6 failed": reply_6_6,
    "6.6 failed timeout": lambda: reply_6_6("timeout"),
    "6.7 dry run": reply_6_7,
    "6.1 withheld": lambda: withheld(reply_6_1()),
    "6.3 withheld": lambda: withheld(reply_6_3()),
    "6.6 withheld": lambda: withheld(reply_6_6()),
    "6.7 withheld dry run": lambda: withheld(reply_6_7()),
    "6.8 paging": reply_paging,
    "6.8 snapshot": reply_snapshot,
    "6.8 snapshot dry run": lambda: reply_snapshot(dry_run=True),
    "2.6 moment": reply_moments,
    "2.7 for entry": reply_for_entry,
    "6.8 empty periods left out": reply_empty_periods,
    "6.8 empty periods filled": lambda: reply_empty_periods("zero"),
    "6.4 not_defined": reply_not_defined,
    "not_permitted": reply_not_permitted,
    "orphans": reply_orphans,
}

# ----------------------------------------------------------------
CATALOG_1_3 = r"""
{"package": "pigeon", "revision": "…",
 "entries": [
   {"name": "emails_sent", "kind": "measure", "description": null, "tags": [],
    "class": "event_count",
    "allows": ["sum", "avg", "min", "max", "median", "percentile", "previous",
               "ytd", "qtd", "mtd", "running", "rolling", "share"],
    "may_be_added_up": {"across_groups": true, "across_periods": true},
    "clocks": ["sent_at"],
    "entities": {"user": "own key", "campaign": "own key"},
    "dimensions": ["account.account_name", "account.plan", "account.region", "billing.country", "billing.role",
                   "campaign.campaign_name", "campaign.channel", "owner.country", "owner.role", "status",
                   "user.country", "user.role"],
    "cannot_reach": [], "business_owner": null, "technical_owner": null, "label": null}],
 "total": 1,
 "refusal": null}
"""

VALUES_1_4 = r"""
{"name": "account.plan", "count_of": "account", "as_of": null,
 "values": [{"value": "agency", "count": 20}, {"value": "free", "count": 240},
            {"value": "pro", "count": 140}, {"value": "starter", "count": 200}],
 "total": 4, "offset": 0, "limit": 50, "refusal": null, "warehouse_error": null}
"""

CHECK_ITEM_5_3 = r"""
{"check": "link_orphans",
 "subject": {"file": "graph.yml", "line": 10, "text": "user -> account: users"},
 "status": "ok",
 "reason": null,
 "read": {"rows": 1797, "whole": true, "sampled_rows": null, "statements": 2, "seconds": 0.0},
 "counts": {"rows": 1797, "blank": 0, "matched": 1797, "orphan_rows": 0, "orphan_keys": 0,
            "targets_reached": 600, "most_rows_per_target": 8},
 "examples": [],
 "message": "Each of 1,797 users has an account: 600 accounts, up to 8 users each.",
 "fix": null,
 "sql": ["…", "…"],
 "tables_read": {"pigeon.users": ["account_id"], "pigeon.accounts": ["account_id"]},
 "warehouse_error": null,
 "technical_owner": null}
"""

FINDING_1_2 = {
    "code": "snapshot_sum",
    "severity": "error",
    "file": "models/credit_balances_daily.yml",
    "line": 7,
    "problem": "credit_balance is sum(balance_usd), but this table is a snapshot (line 5): one row "
    "per account per balance_date. A sum would add each balance once per day.",
    "fix": "credit_balance: last(balance_usd) as usd",
    "technical_owner": None,
}


def catalog_1_3() -> dict:
    return json.loads(CATALOG_1_3)


def values_1_4() -> dict:
    return json.loads(VALUES_1_4)


def check_item_5_3() -> dict:
    return json.loads(CHECK_ITEM_5_3)


def _item(
    check,
    file,
    line,
    text,
    status,
    counts,
    *,
    examples=(),
    fix=None,
    tables=None,
    entity=None,
    rows=None,
) -> dict:
    subject = {"file": file, "line": line, "text": text}
    if entity is not None:
        subject["entity"] = entity
    return {
        "check": check,
        "subject": subject,
        "status": status,
        "reason": None,
        "read": {
            "rows": rows,
            "whole": True,
            "sampled_rows": None,
            "statements": 2,
            "seconds": 0.0,
        },
        "counts": counts,
        "examples": list(examples),
        "message": "stand-in sentence.",
        "fix": fix,
        "sql": ["…"],
        "tables_read": tables or {},
        "warehouse_error": None,
        "technical_owner": None,
    }


def _summary(items) -> dict:
    s = {"fail": 0, "warn": 0, "ok": 0, "not_measured": 0, "stopped": 0, "failed": 0}
    for i in items:
        s[i["status"]] += 1
    return s


def check_report_pigeon() -> dict:
    """'Pigeon as it is': every row of its first table, with the counts it gives (a count it does not
    give is null). Messages and timings are stand-ins."""
    c = check_item_5_3()
    items = [
        _item(
            "key_unique",
            "models/accounts.yml",
            3,
            "account_id: primary account",
            "ok",
            {
                "rows": 600,
                "distinct_keys": 600,
                "blank_keys": 0,
                "repeated_keys": 0,
                "extra_rows": 0,
            },
            rows=600,
        ),
        _item(
            "key_unique",
            "models/users.yml",
            3,
            "user_id: primary user",
            "ok",
            {
                "rows": 1797,
                "distinct_keys": 1797,
                "blank_keys": 0,
                "repeated_keys": None,
                "extra_rows": None,
            },
            rows=1797,
        ),
        _item(
            "key_unique",
            "models/campaigns.yml",
            3,
            "campaign_id: primary campaign",
            "ok",
            {
                "rows": 1530,
                "distinct_keys": 1530,
                "blank_keys": 0,
                "repeated_keys": None,
                "extra_rows": None,
            },
            rows=1530,
        ),
        c,
        _item(
            "link_orphans",
            "graph.yml",
            11,
            "campaign -> account: campaigns",
            "ok",
            {
                "rows": 1530,
                "blank": 0,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": 572,
                "most_rows_per_target": None,
            },
            rows=1530,
        ),
        _item(
            "key_orphans",
            "models/sms_sends.yml",
            3,
            "account_id: foreign account",
            "ok",
            {
                "rows": 29142,
                "blank": 0,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": 350,
                "most_rows_per_target": None,
            },
            rows=29142,
        ),
        _item(
            "key_orphans",
            "models/credit_balances_daily.yml",
            3,
            "account_id: foreign account",
            "ok",
            {
                "rows": 219000,
                "blank": None,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": 600,
                "most_rows_per_target": None,
            },
            rows=219000,
        ),
        _item(
            "key_orphans",
            "models/email_sends.yml",
            3,
            "sender_user_id: foreign user",
            "ok",
            {
                "rows": 120007,
                "blank": None,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            rows=120007,
        ),
        _item(
            "key_orphans",
            "models/email_sends.yml",
            4,
            "campaign_id: foreign campaign",
            "ok",
            {
                "rows": 120007,
                "blank": None,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            rows=120007,
        ),
        _item(
            "key_orphans",
            "models/accounts.yml",
            4,
            "owner_user_id: foreign user as owner",
            "ok",
            {
                "rows": 600,
                "blank": None,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            rows=600,
        ),
        _item(
            "key_orphans",
            "models/accounts.yml",
            5,
            "billing_user_id: foreign user as billing",
            "ok",
            {
                "rows": 600,
                "blank": None,
                "matched": None,
                "orphan_rows": 0,
                "orphan_keys": 0,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            rows=600,
        ),
        _item(
            "route_divergence",
            "graph.yml",
            15,
            "email_sends -> account: through user",
            "ok",
            {
                "pairs": [
                    {
                        "first": "through user",
                        "second": "through campaign",
                        "rows": 120007,
                        "agree": 116345,
                        "disagree": 3662,
                        "only_first": 0,
                        "only_second": 0,
                        "neither": 0,
                    }
                ],
                "picked": "through user",
            },
            rows=120007,
        ),
        _item(
            "snapshot_grain",
            "models/credit_balances_daily.yml",
            5,
            "snapshot: {of: account, every: balance_date}",
            "ok",
            {
                "rows": 219000,
                "distinct_pairs": 219000,
                "repeated_pairs": 0,
                "entities": 600,
                "dates": 365,
                "first_date": "2025-07-01",
                "last_date": "2026-06-30",
            },
            rows=219000,
        ),
        _item(
            "snapshot_gaps",
            "models/credit_balances_daily.yml",
            5,
            "snapshot: {of: account, every: balance_date}",
            "ok",
            {
                "expected_pairs": None,
                "missing_pairs": 0,
                "gap_rate": None,
                "entities_with_gaps": None,
                "closing_days": [
                    {"date": d, "missing": 0}
                    for d in [
                        "2025-07-31",
                        "2025-08-31",
                        "2025-09-30",
                        "2025-10-31",
                        "2025-11-30",
                        "2025-12-31",
                        "2026-01-31",
                        "2026-02-28",
                        "2026-03-31",
                        "2026-04-30",
                        "2026-05-31",
                        "2026-06-30",
                    ]
                ],
                "dates_held": 365,
                "days_between_first_and_last": None,
                "gap_setting": "none",
            },
            rows=219000,
        ),
    ]
    return {
        "package": "pigeon",
        "revision": "…",
        "warehouse": "duckdb",
        "static": {"findings": []},
        "live": {
            "ran": True,
            "reason": None,
            "seconds": 0.0,
            "items": items,
            "warehouse_error": None,
        },
        "compare": None,
        "tests": None,
        "summary": _summary(items),
    }


def check_report_faulted() -> dict:
    """'Pigeon with faults': its five rows, each a fail or a warn item with its examples."""
    items = [
        _item(
            "key_unique",
            "models/accounts.yml",
            3,
            "account_id: primary account",
            "fail",
            {
                "rows": 601,
                "distinct_keys": 600,
                "blank_keys": None,
                "repeated_keys": 1,
                "extra_rows": None,
            },
            examples=[{"key": 138, "rows": 2}],
            rows=601,
            fix="Remove the repeated rows, or point `table:` at a view with one row per account; "
            "if many rows per account is right, write `foreign`.",
            tables={"pigeon.accounts_dup": ["account_id"]},
        ),
        _item(
            "key_orphans",
            "models/sms_sends.yml",
            3,
            "account_id: foreign account",
            "warn",
            {
                "rows": 29151,
                "blank": 2,
                "matched": None,
                "orphan_rows": 7,
                "orphan_keys": 2,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            examples=[
                {"key": 9001, "rows": 4, "member_key": 3},
                {"key": 9002, "rows": 3, "member_key": 4},
            ],
            rows=29151,
            fix="stand-in fix.",
        ),
        _item(
            "snapshot_grain",
            "models/credit_balances_daily.yml",
            5,
            "snapshot: {of: account, every: balance_date}",
            "fail",
            {
                "rows": 219001,
                "distinct_pairs": 219000,
                "repeated_pairs": 1,
                "entities": None,
                "dates": None,
                "first_date": None,
                "last_date": None,
            },
            examples=[{"key": 17, "date": "2026-01-15", "rows": 2}],
            rows=219001,
            fix="stand-in fix.",
        ),
        _item(
            "snapshot_gaps",
            "models/credit_balances_daily.yml",
            5,
            "snapshot: {of: account, every: balance_date}",
            "warn",
            {
                "expected_pairs": None,
                "missing_pairs": 1,
                "gap_rate": None,
                "entities_with_gaps": None,
                "closing_days": [],
                "dates_held": None,
                "days_between_first_and_last": None,
                "gap_setting": "none",
            },
            examples=[{"key": 17, "date": "2026-01-15"}],
            rows=None,
            fix="stand-in fix.",
        ),
        _item(
            "key_orphans",
            "models/email_sends.yml",
            4,
            "campaign_id: foreign campaign",
            "warn",
            {
                "rows": 120007,
                "blank": None,
                "matched": None,
                "orphan_rows": 5,
                "orphan_keys": 1,
                "targets_reached": None,
                "most_rows_per_target": None,
            },
            rows=120007,
            fix="stand-in fix.",
        ),
    ]
    return {
        "package": "pigeon",
        "revision": "…",
        "warehouse": "duckdb",
        "static": {"findings": []},
        "live": {
            "ran": True,
            "reason": None,
            "seconds": 0.0,
            "items": items,
            "warehouse_error": None,
        },
        "compare": None,
        "tests": None,
        "summary": _summary(items),
    }


def check_report_package_invalid() -> dict:
    return {
        "package": "pigeon",
        "revision": None,
        "warehouse": "duckdb",
        "static": {"findings": [dict(FINDING_1_2)]},
        "live": {
            "ran": False,
            "reason": "package_error",
            "seconds": 0.0,
            "items": [],
            "warehouse_error": None,
        },
        "compare": None,
        "tests": None,
        "summary": {"fail": 0, "warn": 0, "ok": 0, "not_measured": 0, "stopped": 0, "failed": 0},
    }


def profile_table() -> dict:
    """profile(pkg, "credit_balances_daily") on Pigeon. balance_usd is DECIMAL. Other fields are
    stand-ins."""
    return {
        "package": "pigeon",
        "warehouse": "duckdb",
        "schema": "pigeon",
        "table": "credit_balances_daily",
        "status": "ok",
        "read": {
            "rows": 219000,
            "whole": True,
            "sampled_rows": None,
            "row_estimate": None,
            "statements": 1,
            "seconds": 0.0,
        },
        "tables": None,
        "rows": 219000,
        "columns": [
            {
                "name": "account_id",
                "type": "INTEGER",
                "blank": 0,
                "distinct": 600,
                "unique": False,
                "values": None,
                "first": None,
                "last": None,
            },
            {
                "name": "balance_date",
                "type": "DATE",
                "blank": 0,
                "distinct": 365,
                "unique": False,
                "values": None,
                "first": "2025-07-01",
                "last": "2026-06-30",
            },
            {
                "name": "balance_usd",
                "type": "DECIMAL(12,2)",
                "blank": None,
                "distinct": None,
                "unique": None,
                "values": None,
                "first": None,
                "last": None,
            },
        ],
        "not_profiled": [],
        "grain_checks": [],
        "snapshot": {
            "looks_like": True,
            "of": ["account_id"],
            "every": "balance_date",
            "fill": 1.0,
            "missing_pairs": 0,
        },
        "message": "looks like a snapshot: 600 x 365 = 219,000",
        "sql": ["…"],
        "warehouse_error": None,
    }


def profile_listing() -> dict:
    """Types and estimates are stand-ins."""
    cols = {
        "accounts": [
            "account_id",
            "owner_user_id",
            "billing_user_id",
            "created_at",
            "account_name",
            "plan",
            "region",
        ],
        "campaigns": ["campaign_id", "account_id", "campaign_name", "channel"],
        "credit_balances_daily": ["account_id", "balance_date", "balance_usd"],
        "email_sends": ["sender_user_id", "campaign_id", "sent_at", "status"],
        "sms_sends": ["account_id", "sent_at", "segments", "cost_usd"],
        "users": ["user_id", "account_id", "created_at", "country", "role"],
    }
    return {
        "package": "pigeon",
        "warehouse": "duckdb",
        "schema": "pigeon",
        "table": None,
        "status": "ok",
        "read": {
            "rows": None,
            "whole": None,
            "sampled_rows": None,
            "row_estimate": None,
            "statements": 1,
            "seconds": 0.0,
        },
        "tables": [
            {
                "name": t,
                "kind": "table",
                "row_estimate": None,
                "declared_keys": [],
                "columns": [{"name": c, "type": "VARCHAR"} for c in cs],
            }
            for t, cs in cols.items()
        ],
        "rows": None,
        "columns": None,
        "not_profiled": [],
        "grain_checks": [],
        "snapshot": None,
        "message": "stand-in verdict line.",
        "sql": ["…"],
        "warehouse_error": None,
    }


REPORTS = {
    "catalog 1.3": ("Catalog", catalog_1_3),
    "values 1.4": ("Values", values_1_4),
    "check report pigeon": ("CheckReport", check_report_pigeon),
    "check report faulted": ("CheckReport", check_report_faulted),
    "check report package invalid": ("CheckReport", check_report_package_invalid),
    "profile table": ("Profile", profile_table),
    "profile listing": ("Profile", profile_listing),
}


@pytest.fixture
def query_reply():
    """query_reply(name) -> a fresh JSON reply of QUERY_REPLIES."""
    return lambda name: QUERY_REPLIES[name]()


@pytest.fixture
def report_json():
    """report_json(name) -> (type name, a fresh JSON report of REPORTS)."""
    return lambda name: (REPORTS[name][0], REPORTS[name][1]())


@pytest.fixture
def ex():
    import types

    return types.SimpleNamespace(
        **{
            k: v
            for k, v in globals().items()
            if not k.startswith("_") and k not in ("pytest", "json", "copy")
        }
    )
