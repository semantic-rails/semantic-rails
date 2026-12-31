"""The loader: the structural codes through `load_package_texts`, each at its file and line, with what
its fix names."""

from __future__ import annotations

import pytest

POSTGRES_PACKAGE = """package: shop
warehouse: postgres
schema: analytics
connection:
  host: db.internal
  port: 5432
  database: shop
  user_env: SHOP_PG_USER
  password_env: SHOP_PG_PASSWORD
"""


# ---------------------------------------------------------------- package.yml
PACKAGE_625 = """package: pigeon
warehose: duckdb
timezone: UTC
week_start: monday
fill:
  empty_periods: false
  snapshot_gaps: none
connection: {password: x}
"""


@pytest.fixture
def package_625(pigeon_texts, load):
    pigeon_texts["package.yml"] = PACKAGE_625
    return load(pigeon_texts)


def test_package_yml_misspelt_key_is_unknown_key_listing_the_accepted_keys(package_625, found):
    unknown = [f for f in found(package_625, "unknown_key") if f.line == 2]
    assert len(unknown) == 1 and "warehouse" in unknown[0].fix


def test_package_yml_empty_periods_false_is_bad_value_naming_none_or_zero(package_625, found):
    (bad,) = [f for f in found(package_625, "bad_value") if f.line == 6]
    assert "none" in bad.fix and "zero" in bad.fix


def test_package_yml_schema_removed_is_missing_key_at_line_1(package_625, found):
    assert any(
        f.line == 1 and f.file == "package.yml" and "schema" in f.fix
        for f in found(package_625, "missing_key")
    )


def test_package_yml_secret_written_as_a_value_is_unknown_key_naming_its_env_key(
    package_625, found
):
    secret = [f for f in found(package_625, "unknown_key") if f.line == 8]
    assert len(secret) == 1 and "password_env" in secret[0].fix


def test_package_yml_faults_are_all_in_one_reply_and_stop_the_load(package_625):
    assert {f.code for f in package_625.findings} >= {"unknown_key", "bad_value", "missing_key"}
    assert package_625.loaded is None


# ---------------------------------------------------------------- connection:
def test_a_duckdb_connection_path_loads_and_is_kept_as_data(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "package.yml",
        "schema: pigeon\n",
        "schema: pigeon\nconnection: {path: pigeon.duckdb}\n",
    )
    result = load(pigeon_texts)
    assert result.findings == ()
    assert dict(result.loaded.connection) == {"path": "pigeon.duckdb"}


def test_a_duckdb_path_env_loads_as_a_name_and_reads_no_variable(
    pigeon_texts, load, edit, monkeypatch
):
    edit(
        pigeon_texts,
        "package.yml",
        "schema: pigeon\n",
        "schema: pigeon\nconnection: {path_env: PIGEON_DUCKDB}\n",
    )
    monkeypatch.delenv("PIGEON_DUCKDB", raising=False)
    unset = load(dict(pigeon_texts))
    monkeypatch.setenv("PIGEON_DUCKDB", "a-path-the-loader-must-not-read.duckdb")
    set_ = load(dict(pigeon_texts))
    assert unset.findings == set_.findings == ()
    assert unset.loaded.revision == set_.loaded.revision
    assert dict(set_.loaded.connection) == {"path_env": "PIGEON_DUCKDB"}


def test_the_reference_postgres_sketch_loads_and_keeps_the_env_names_as_data(pigeon_texts, load):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE
    result = load(pigeon_texts)
    assert result.findings == ()
    assert dict(result.loaded.connection) == {
        "host": "db.internal",
        "port": 5432,
        "database": "shop",
        "user_env": "SHOP_PG_USER",
        "password_env": "SHOP_PG_PASSWORD",
    }


@pytest.mark.parametrize(
    "key, value",
    [("host", "db.internal"), ("schema", "pigeon"), ("statement_timeout_seconds", "5")],
)
def test_a_connection_key_duckdb_does_not_take_is_unknown_key_naming_its_options(
    pigeon_texts, load, edit, line_of, found, key, value
):
    text = edit(
        pigeon_texts,
        "package.yml",
        "schema: pigeon\n",
        f"schema: pigeon\nconnection:\n  path: p.duckdb\n  {key}: {value}\n",
    )
    (finding,) = found(load(pigeon_texts), "unknown_key")
    assert (finding.file, finding.line) == ("package.yml", line_of(text, f"  {key}:"))
    assert "path, path_env" in finding.fix


@pytest.mark.parametrize("key", ["schema", "statement_timeout_seconds"])
def test_schema_and_statement_timeout_are_not_connection_keys_on_postgres_either(
    pigeon_texts, load, line_of, found, key
):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE + f"  {key}: x\n"
    (finding,) = found(load(pigeon_texts), "unknown_key")
    assert finding.line == line_of(pigeon_texts["package.yml"], f"  {key}:")


@pytest.mark.parametrize("secret", ["password"])
def test_a_secret_written_as_a_value_on_postgres_is_unknown_key_naming_its_env_key(
    pigeon_texts, load, line_of, found, secret
):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE.replace(
        f"  {secret}_env: SHOP_PG_{secret.upper()}", f"  {secret}: hunter2"
    )
    (finding,) = found(load(pigeon_texts), "unknown_key")
    assert finding.line == line_of(pigeon_texts["package.yml"], f"  {secret}:")
    assert f"{secret}_env" in finding.fix


def test_a_secret_finding_never_echoes_the_value(pigeon_texts, load):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE.replace(
        "  password_env: SHOP_PG_PASSWORD", "  password: hunter2-value"
    )
    for finding in load(pigeon_texts).findings:
        assert "hunter2-value" not in finding.problem and "hunter2-value" not in finding.fix


@pytest.mark.parametrize(
    "key, names",
    [
        ("default_db", "connection"),
        ("schema_version", None),
        ("seed", None),
        ("defaults", None),
        ("environments", None),
        ("meta", None),
        ("observation_scope", None),
    ],
)
def test_a_retired_package_key_is_unknown_key(pigeon_texts, load, edit, line_of, found, key, names):
    text = edit(pigeon_texts, "package.yml", "schema: pigeon\n", f"schema: pigeon\n{key}: x\n")
    (finding,) = found(load(pigeon_texts), "unknown_key")
    assert finding.line == line_of(text, f"{key}:")
    if names:
        assert names in finding.fix


# ---------------------------------------------------------------- package.yml values
def test_an_unknown_iana_zone_is_bad_value_at_its_line(pigeon_texts, load, edit, has, show):
    edit(pigeon_texts, "package.yml", "timezone: UTC", "timezone: Mars/Olympus_Mons")
    result = load(pigeon_texts)
    assert has(result, "bad_value", "package.yml", 4), show(result)


@pytest.mark.parametrize("zone", ["America/Denver", "US/Mountain", "Etc/UTC", "GMT0", "EST5EDT"])
def test_an_iana_zone_or_alias_loads_as_written(pigeon_texts, load, edit, zone):
    edit(pigeon_texts, "package.yml", "timezone: UTC", f"timezone: {zone}")
    result = load(pigeon_texts)
    assert result.findings == () and result.loaded.timezone == zone


@pytest.mark.parametrize(
    "written, exact",
    [
        ("america/denver", "America/Denver"),
        ("AMERICA/DENVER", "America/Denver"),
        ("us/mountain", "US/Mountain"),
        ("utc", "UTC"),
    ],
)
def test_a_zone_in_another_case_is_bad_value_naming_the_exact_one(
    pigeon_texts, load, edit, found, written, exact
):
    # On every machine: a file system that ignores case would load the zone.
    edit(pigeon_texts, "package.yml", "timezone: UTC", f"timezone: {written}")
    (finding,) = found(load(pigeon_texts), "bad_value")
    assert (finding.file, finding.line) == ("package.yml", 4)
    assert finding.problem == f"timezone is not written as the IANA list writes it: {exact}."
    assert finding.fix == f"write timezone: {exact}"


@pytest.mark.parametrize(
    "old, new, line",
    [
        ("warehouse: duckdb", "warehouse: oracle", 2),
        ("week_start: monday", "week_start: tuesday", 5),
        ("snapshot_gaps: none", "snapshot_gaps: zero", 8),
    ],
    ids=["warehouse", "week_start", "snapshot_gaps"],
)
def test_a_package_value_outside_its_list_is_bad_value_at_its_line(
    pigeon_texts, load, edit, has, show, old, new, line
):
    edit(pigeon_texts, "package.yml", old, new)
    result = load(pigeon_texts)
    assert has(result, "bad_value", "package.yml", line), show(result)


def test_a_package_name_in_capitals_is_bad_name(pigeon_texts, load, edit, has, show):
    edit(pigeon_texts, "package.yml", "package: pigeon", "package: Pigeon")
    result = load(pigeon_texts)
    assert has(result, "bad_name", "package.yml", 1), show(result)


# "A package name taken from the folder, when `package:` is left out, is held to the rule for a
# written name." The folder's name is load_package_texts' root.
@pytest.mark.parametrize("root", ["Pigeon", "pigeon-data", "pigeon data"])
def test_a_package_name_taken_from_a_folder_against_the_name_rule_is_bad_name(
    pigeon_texts, load, edit, root
):
    edit(pigeon_texts, "package.yml", "package: pigeon\n", "")
    result = load(pigeon_texts, root=root)
    assert result.package is None
    assert ("error", "bad_name") in {(f.severity, f.code) for f in result.findings}


def test_a_package_name_taken_from_a_folder_inside_the_name_rule_loads_with_that_name(
    pigeon_texts, load, edit
):
    edit(pigeon_texts, "package.yml", "package: pigeon\n", "")
    result = load(pigeon_texts, root="pigeon_data")
    assert result.package is not None, [f.code for f in result.findings]
    assert result.package.name == "pigeon_data"
    assert "bad_name" not in {f.code for f in result.findings}


def test_a_missing_warehouse_is_missing_key_at_line_1_naming_warehouse(
    pigeon_texts, load, edit, found
):
    edit(pigeon_texts, "package.yml", "warehouse: duckdb\n", "")
    (finding,) = found(load(pigeon_texts), "missing_key")
    assert (finding.file, finding.line) == ("package.yml", 1) and "warehouse" in finding.fix


def test_an_unknown_fill_key_is_unknown_key(pigeon_texts, load, edit, has, show):
    edit(
        pigeon_texts,
        "package.yml",
        "  snapshot_gaps: none\n",
        "  snapshot_gaps: none\n  zero_fill: true\n",
    )
    result = load(pigeon_texts)
    assert has(result, "unknown_key", "package.yml", 9), show(result)


# ---------------------------------------------------------------- graph.yml
@pytest.mark.parametrize(
    "old, new, needle",
    [
        (
            "links:\n  user -> account: users\n  campaign -> account: campaigns\n",
            "links:\n  - user -> account: users\n  - campaign -> account: campaigns\n",
            "links:",
        ),
        ("entities: [account, user, campaign]", "entities: account", "entities: account"),
        (
            "routes:\n  email_sends -> account: through user",
            "routes:\n  - email_sends -> account: through user",
            "routes:",
        ),
        ("entities: [account, user, campaign]", "entities: {account: [x]}", "entities:"),
    ],
    ids=["links as a list", "entities as a string", "routes as a list", "entity options not a map"],
)
def test_a_graph_value_of_the_wrong_shape_is_bad_value_at_its_line(
    pigeon_texts, load, edit, line_of, has, show, old, new, needle
):
    text = edit(pigeon_texts, "graph.yml", old, new)
    result = load(pigeon_texts)
    assert has(result, "bad_value", "graph.yml", line_of(text, needle)), show(result)


def test_an_unknown_entity_option_is_unknown_key(pigeon_texts, load, edit, has, show):
    edit(
        pigeon_texts,
        "graph.yml",
        "entities: [account, user, campaign]",
        "entities: {account: {hidden: true}, user: {}, campaign: {}}",
    )
    result = load(pigeon_texts)
    assert has(result, "unknown_key", "graph.yml", 1), show(result)


def test_entities_as_a_map_of_options_load_like_the_list(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "graph.yml",
        "entities: [account, user, campaign]",
        "entities: {account: {}, user: {}, campaign: {disallowed_names: [cmp]}}",
    )
    result = load(pigeon_texts)
    assert result.findings == ()
    assert result.loaded.graph.entities["campaign"].disallowed_names == ("cmp",)


def test_an_entity_name_in_capitals_is_bad_name(pigeon_texts, load, edit, has, show):
    edit(
        pigeon_texts,
        "graph.yml",
        "entities: [account, user, campaign]",
        "entities: [account, user, campaign, Slot]",
    )
    result = load(pigeon_texts)
    assert has(result, "bad_name", "graph.yml", 1), show(result)


def test_a_link_long_form_with_a_description_loads(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "graph.yml",
        "  user -> account: users\n",
        "  user -> account:\n    model: users\n    description: Each user belongs to one account.\n",
    )
    result = load(pigeon_texts)
    assert result.findings == ()
    link = result.loaded.graph.links[0]
    assert (link.model, link.description) == ("users", "Each user belongs to one account.")


def test_a_link_long_form_without_model_is_missing_key_at_its_line(
    pigeon_texts, load, edit, line_of, found
):
    text = edit(
        pigeon_texts,
        "graph.yml",
        "  user -> account: users\n",
        "  user -> account:\n    description: Each user belongs to one account.\n",
    )
    (finding,) = found(load(pigeon_texts), "missing_key")
    assert (finding.file, finding.line) == ("graph.yml", line_of(text, "user -> account:"))
    assert "model" in finding.fix


# ---------------------------------------------------------------- a model file
ACCOUNTS_625 = """table: accounts
keys:
  account_id: primary account
  owner_user_id: foreign user as owner
  billing_user_id: foreign user as billing
dimensions: plan
valid: [valid_from]
snapshot: [account]
measures:
  accounts: 3
times: [created_at]
"""


@pytest.fixture
def accounts_625(pigeon_texts, load):
    pigeon_texts["models/accounts.yml"] = ACCOUNTS_625
    return load(pigeon_texts)


@pytest.mark.parametrize(
    "needle", ["dimensions: plan", "valid: [valid_from]", "snapshot: [account]", "accounts: 3"]
)
def test_the_model_file_of_the_reference_gives_bad_value_at_each_line(
    accounts_625, has, show, line_of, needle
):
    assert has(accounts_625, "bad_value", "models/accounts.yml", line_of(ACCOUNTS_625, needle)), (
        show(accounts_625)
    )


def test_the_model_file_of_the_reference_gives_unknown_key_for_times_naming_clocks(
    accounts_625, found, line_of
):
    (finding,) = [f for f in found(accounts_625, "unknown_key") if f.file == "models/accounts.yml"]
    assert finding.line == line_of(ACCOUNTS_625, "times:") and "clocks" in finding.fix


def test_a_model_without_table_is_missing_key_at_line_1_naming_table(
    pigeon_texts, load, edit, found
):
    edit(pigeon_texts, "models/sms_sends.yml", "table: sms_sends\n", "")
    (finding,) = found(load(pigeon_texts), "missing_key")
    assert (finding.file, finding.line) == ("models/sms_sends.yml", 1) and "table" in finding.fix


def test_a_map_item_in_dimensions_is_bad_value_whose_fix_shows_derived(
    pigeon_texts, load, edit, found
):
    edit(
        pigeon_texts,
        "models/email_sends.yml",
        "dimensions: [status]",
        "dimensions: [status, {is_bounce: status}]",
    )
    (finding,) = found(load(pigeon_texts), "bad_value")
    assert (finding.file, finding.line) == ("models/email_sends.yml", 6)
    assert "derived" in finding.fix


def test_shared_written_as_a_string_is_bad_value(pigeon_texts, load, edit, has, show):
    edit(
        pigeon_texts,
        "models/campaigns.yml",
        "table: campaigns\n",
        'table: campaigns\nshared: "yes"\n',
    )
    result = load(pigeon_texts)
    assert has(result, "bad_value", "models/campaigns.yml", 2), show(result)


def test_shared_true_loads(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "models/campaigns.yml",
        "table: campaigns\n",
        "table: campaigns\nshared: true\n",
    )
    result = load(pigeon_texts)
    assert result.findings == () and result.loaded.models["campaigns"].shared is True


# ---------------------------------------------------------------- table: and schema: are names
NOT_NAMES = {  # each written as YAML, a double-quoted scalar where an escape is needed
    "empty": '""',
    "a line break": '"camp\\naigns"',
    "a tab": '"camp\\taigns"',
    "another control character": '"camp\\x01aigns"',
    "a double quote": "'camp\"aigns'",
    "a dot inside quotes": "'\"my.table\"'",
    "a part of 256 characters": "c" * 256,
    "a dotted part of 256 characters": "other." + "c" * 256,
}
TAKEN_AS_WRITTEN = {
    "a part of 255 characters": "c" * 255,
    "dotted parts of 255 characters": "o" * 255 + "." + "c" * 255,
    "capitals and a dash": "Camp-Aigns",
    "a space": "'camp aigns'",
}


@pytest.mark.parametrize("value", list(NOT_NAMES.values()), ids=list(NOT_NAMES))
def test_a_table_that_is_no_name_is_bad_value_at_its_line(
    pigeon_texts, load, edit, line_of, has, show, value
):
    text = edit(pigeon_texts, "models/campaigns.yml", "table: campaigns\n", f"table: {value}\n")
    result = load(pigeon_texts)
    assert has(result, "bad_value", "models/campaigns.yml", line_of(text, "table:")), show(result)
    assert result.loaded is None


@pytest.mark.parametrize("value", list(NOT_NAMES.values()), ids=list(NOT_NAMES))
def test_a_schema_that_is_no_name_is_bad_value_at_its_line(
    pigeon_texts, load, edit, line_of, has, show, value
):
    text = edit(pigeon_texts, "package.yml", "schema: pigeon\n", f"schema: {value}\n")
    result = load(pigeon_texts)
    assert has(result, "bad_value", "package.yml", line_of(text, "schema:")), show(result)
    assert result.loaded is None


@pytest.mark.parametrize("value", list(TAKEN_AS_WRITTEN.values()), ids=list(TAKEN_AS_WRITTEN))
def test_a_table_or_schema_inside_the_rule_is_taken_as_written(
    pigeon_texts, load, edit, line_of, found, value
):
    # "Everything else is taken as written and quoted by the renderer, as now"
    for path, old, key in (
        ("models/campaigns.yml", "table: campaigns\n", "table:"),
        ("package.yml", "schema: pigeon\n", "schema:"),
    ):
        texts = dict(pigeon_texts)
        text = edit(texts, path, old, f"{key} {value}\n")
        result = load(texts)
        assert [
            f for f in found(result, "bad_value") if (f.file, f.line) == (path, line_of(text, key))
        ] == []
        assert result.loaded is not None, [(f.code, f.file, f.line) for f in result.findings]


# ---------------------------------------------------------------- measures: long form
SMS_LONG = """  sms_cost:
    is: sum(cost_usd) as usd
{extra}"""


def long_sms(pigeon_texts, edit, extra: str) -> str:
    return edit(
        pigeon_texts,
        "models/sms_sends.yml",
        "  sms_cost: sum(cost_usd) as usd\n",
        SMS_LONG.format(extra=extra),
    )


def test_an_allow_entry_that_is_not_an_operation_is_allow_unknown(
    pigeon_texts, load, edit, line_of, found
):
    text = long_sms(pigeon_texts, edit, "    allow: [avg, average]\n")
    (finding,) = found(load(pigeon_texts), "allow_unknown")
    assert (finding.file, finding.line) == ("models/sms_sends.yml", line_of(text, "allow:"))
    assert "avg" in finding.fix and "percentile" in finding.fix


def test_a_measure_long_form_without_is_is_missing_key_at_the_long_form_line(
    pigeon_texts, load, edit, line_of, found
):
    text = edit(
        pigeon_texts,
        "models/sms_sends.yml",
        "  sms_cost: sum(cost_usd) as usd\n",
        "  sms_cost:\n    description: What each SMS cost.\n",
    )
    (finding,) = found(load(pigeon_texts), "missing_key")
    assert (finding.file, finding.line) == ("models/sms_sends.yml", line_of(text, "sms_cost:"))


def test_a_measure_long_form_with_is_alone_loads_as_the_line(pigeon_texts, load, edit, pigeon_load):
    long_sms(pigeon_texts, edit, "")
    result = load(pigeon_texts)
    assert result.findings == ()
    assert result.loaded.measures["sms_cost"].tree == pigeon_load.loaded.measures["sms_cost"].tree


def test_a_measure_long_form_keeps_description_internal_and_tags(pigeon_texts, load, edit, line_of):
    text = long_sms(
        pigeon_texts,
        edit,
        "    description: What each SMS cost.\n    internal: true\n    tags: [finance, sms]\n",
    )
    measure = load(pigeon_texts).loaded.measures["sms_cost"]
    assert (measure.description, measure.internal, measure.tags) == (
        "What each SMS cost.",
        True,
        ("finance", "sms"),
    )
    assert measure.line == line_of(text, "sms_cost:")


def test_a_measure_name_in_capitals_is_bad_name(pigeon_texts, load, edit, has, show):
    edit(pigeon_texts, "models/sms_sends.yml", "  sms_sent: count()", "  SmsSent: count()")
    result = load(pigeon_texts)
    assert has(result, "bad_name", "models/sms_sends.yml", 7), show(result)


# ---------------------------------------------------------------- description (and no caveat)
@pytest.mark.parametrize(
    "value",
    ['"one line\\nand another"', "x" * 501, "[a, b]", "42"],
    ids=["a line break", "501 characters", "a list", "a number"],
)
def test_a_description_that_is_not_one_line_of_at_most_500_characters_is_text_too_long(
    pigeon_texts, load, edit, has, show, value
):
    edit(
        pigeon_texts,
        "models/campaigns.yml",
        "table: campaigns\n",
        f"table: campaigns\ndescription: {value}\n",
    )
    result = load(pigeon_texts)
    assert has(result, "text_too_long", "models/campaigns.yml", 2), show(result)


def test_a_description_of_500_characters_loads(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "models/campaigns.yml",
        "table: campaigns\n",
        "table: campaigns\ndescription: " + "x" * 500 + "\n",
    )
    result = load(pigeon_texts)
    assert result.findings == () and len(result.loaded.models["campaigns"].description) == 500


def test_a_metric_description_with_a_line_break_is_text_too_long(
    pigeon_texts, load, edit, line_of, has, show
):
    text = edit(
        pigeon_texts,
        "metrics/balances.yml",
        "  description: The average day's total credit balance across all accounts.",
        '  description: "first\\nsecond"',
    )
    result = load(pigeon_texts)
    assert has(result, "text_too_long", "metrics/balances.yml", line_of(text, "description:")), (
        show(result)
    )


CAVEAT_PLACES = {
    "a model": (
        "models/campaigns.yml",
        "table: campaigns\n",
        "table: campaigns\ncaveat: Campaigns before 2025 were imported by hand.\n",
    ),
    "a measure": (
        "models/sms_sends.yml",
        "  sms_cost: sum(cost_usd) as usd\n",
        "  sms_cost:\n    is: sum(cost_usd) as usd\n    caveat: Before 2026 in cents.\n",
    ),
    "a metric": (
        "metrics/balances.yml",
        "  description: The average",
        "  caveat: Balances before 2026 are estimates.\n  description: The average",
    ),
    "a link": (
        "graph.yml",
        "  user -> account: users\n",
        "  user -> account:\n    model: users\n"
        "    caveat: Users created before 2025 were moved between accounts by hand.\n",
    ),
}


@pytest.mark.parametrize("place", list(CAVEAT_PLACES))
def test_a_caveat_is_unknown_key_at_its_line_and_the_package_does_not_load(
    pigeon_texts, load, edit, line_of, has, show, place
):
    file, old, new = CAVEAT_PLACES[place]
    text = edit(pigeon_texts, file, old, new)
    result = load(pigeon_texts)
    assert has(result, "unknown_key", file, line_of(text, "caveat:")), show(result)
    assert result.loaded is None and result.package is None


@pytest.mark.parametrize("place", list(CAVEAT_PLACES))
def test_a_caveat_is_one_finding_and_never_text_too_long(pigeon_texts, load, edit, show, place):
    # "`text_too_long` speaks of `description` only", so a caveat of 501 characters is still the
    # unknown key and nothing else
    file, old, new = CAVEAT_PLACES[place]
    edit(pigeon_texts, file, old, new.replace("caveat: ", "caveat: " + "x" * 501 + " "))
    result = load(pigeon_texts)
    assert [(f.code, f.file) for f in result.findings].count(("unknown_key", file)) == 1, show(
        result
    )
    assert "text_too_long" not in [f.code for f in result.findings], show(result)


def test_the_fix_for_a_caveat_does_not_offer_caveat_as_a_key_to_write(
    pigeon_texts, load, edit, found
):
    # The fix names "the keys accepted at that place", and caveat is not one of them
    file, old, new = CAVEAT_PLACES["a model"]
    edit(pigeon_texts, file, old, new)
    (finding,) = found(load(pigeon_texts), "unknown_key")
    assert "description" in finding.fix


# ---------------------------------------------------------------- a metrics file
BALANCES_625 = """avg_account_balance: avg(credit_balance per account)
avg_daily_balance:
  formula: avg(credit_balance per day)
  description: [a, b]
"""


@pytest.fixture
def balances_625(pigeon_texts, load):
    pigeon_texts["metrics/balances.yml"] = BALANCES_625
    return load(pigeon_texts)


def test_the_metrics_file_of_the_reference_gives_unknown_key_missing_key_and_text_too_long(
    balances_625,
):
    assert sorted(
        (f.code, f.line) for f in balances_625.findings if f.file == "metrics/balances.yml"
    ) == [("missing_key", 2), ("text_too_long", 4), ("unknown_key", 3)]


def test_a_metrics_header_line_is_bad_value_at_line_1(pigeon_texts, load, edit, has, show):
    edit(pigeon_texts, "metrics/emails.yml", "delivery_rate:", "metrics:\n  delivery_rate:")
    result = load(pigeon_texts)
    assert has(result, "bad_value", "metrics/emails.yml", 1), show(result)


@pytest.mark.parametrize("key", ["allow", "gaps"])
def test_allow_and_gaps_on_a_metric_are_unknown_key(
    pigeon_texts, load, edit, line_of, has, show, key
):
    text = edit(
        pigeon_texts,
        "metrics/balances.yml",
        "  description: The average",
        f"  {key}: [avg]\n  description: The average",
    )
    result = load(pigeon_texts)
    assert has(result, "unknown_key", "metrics/balances.yml", line_of(text, f"{key}:")), show(
        result
    )


def test_a_metric_name_in_capitals_is_bad_name(pigeon_texts, load, edit, has, show):
    edit(pigeon_texts, "metrics/emails.yml", "delivery_rate:", "DeliveryRate:")
    result = load(pigeon_texts)
    assert has(result, "bad_name", "metrics/emails.yml", 1), show(result)


def test_a_metric_long_form_keeps_internal_and_tags(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "metrics/balances.yml",
        "  description: The average",
        "  internal: true\n  tags: [finance]\n  description: The average",
    )
    metric = load(pigeon_texts).loaded.metrics["avg_daily_balance"]
    assert (metric.internal, metric.tags) == (True, ("finance",))


# DuckDB reads a file or an address of a name like these where the database has no such table.
LIKE_A_FILE = (
    "exports/plans.csv",
    "plans.JSON",
    "plans.csv.gz",
    "'*.parquet'",
    "s3://bucket/plans.parquet",
    "https://example.com/plans",
    "https://example.invalid/data",
    "'https://example.com/plans.csv?page=2'",
    "json",  # the package's schema and a dot come before it
    "/data/plans.a_later_format",
    "'C:\\data\\plans.a_later_format'",
)
NOT_LIKE_A_FILE = ("json.plans", "plans_csv", "raw.csvs", "/BIC/AZPLANS", "R/D.plans", "lake.db.x")


@pytest.mark.parametrize("warehouse", ["duckdb", "motherduck", "ducklake", "postgres"])
@pytest.mark.parametrize("value", [*LIKE_A_FILE, *NOT_LIKE_A_FILE])
def test_a_table_named_like_a_file_is_bad_value_where_duckdb_would_read_one(
    pigeon_texts, load, edit, line_of, found, warehouse, value
):
    edit(pigeon_texts, "package.yml", "warehouse: duckdb\n", f"warehouse: {warehouse}\n")
    text = edit(pigeon_texts, "models/campaigns.yml", "table: campaigns\n", f"table: {value}\n")
    at = [f for f in found(load(pigeon_texts), "bad_value") if f.file == "models/campaigns.yml"]
    if warehouse == "postgres" or value in NOT_LIKE_A_FILE:
        assert at == []
    else:
        assert [f.line for f in at] == [line_of(text, "table:")]
        assert "create a view" in at[0].fix


@pytest.mark.parametrize("warehouse", ["duckdb", "motherduck", "ducklake", "postgres"])
@pytest.mark.parametrize("value", [*LIKE_A_FILE, *NOT_LIKE_A_FILE])
def test_a_loads_table_named_like_a_file_is_bad_value_there_too(
    pigeon_texts, load, edit, line_of, found, warehouse, value
):
    loads = f"loads:\n  table: {value}\n  name: table_name\n  through: loaded_through\n"
    text = edit(
        pigeon_texts, "package.yml", "warehouse: duckdb\n", f"warehouse: {warehouse}\n{loads}"
    )
    at = [f for f in found(load(pigeon_texts), "bad_value") if f.file == "package.yml"]
    if warehouse == "postgres" or value in NOT_LIKE_A_FILE:
        assert at == []
    else:
        assert [f.line for f in at] == [line_of(text, "table:")]
        assert "create a view" in at[0].fix


@pytest.mark.parametrize(
    ("value", "refused"),
    [("/data/plans", True), ("s3://bucket", True), ("'plans.csv?'", True), ("raw.json", False)],
)
def test_a_schema_named_like_a_folder_or_an_address_is_bad_value_on_duckdb(
    pigeon_texts, load, edit, found, value, refused
):
    edit(pigeon_texts, "package.yml", "schema: pigeon\n", f"schema: {value}\n")
    assert [f.file for f in found(load(pigeon_texts), "bad_value")] == ["package.yml"] * refused
