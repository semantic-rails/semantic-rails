"""Fixtures for the unit tests tests of boundary 6, the public API.

Every Package here is built in memory with the loader's entry function `load_package_texts` (a test
of one boundary may use an earlier boundary's entry functions to build its input; "With Pigeon as
load_package_texts(...).package"). Nothing here opens a warehouse or writes a file."""

from __future__ import annotations

import types

import pytest


@pytest.fixture(scope="session")
def pigeon_files(_pigeon_texts_once) -> types.MappingProxyType:
    """Pigeon's ten files as {path inside the package: text}."""
    return _pigeon_texts_once


@pytest.fixture(scope="session")
def pkg(pigeon_load):
    """Pigeon's public Package."""
    return pigeon_load.package


def _load(files: dict[str, str]):
    from semantic_rails.loader import load_package_texts

    result = load_package_texts(files, root="pigeon")
    assert result.package is not None, [f.code for f in result.findings]
    return result.package


@pytest.fixture(scope="session")
def pkg_without_routes(pigeon_files):
    """Pigeon with its routes line removed. It still loads."""
    files = dict(pigeon_files)
    files["graph.yml"] = (
        "\n".join(
            line
            for line in files["graph.yml"].splitlines()
            if not line.startswith("routes:") and "email_sends -> account" not in line
        )
        + "\n"
    )
    return _load(files)


@pytest.fixture(scope="session")
def pkg_with_disallowed_name(pigeon_files):
    """Pigeon whose account entity lists the disallowed name `caid` (graph.yml's own commented form)."""
    files = dict(pigeon_files)
    files["graph.yml"] = files["graph.yml"].replace(
        "entities: [account, user, campaign]",
        "entities:\n  account: {disallowed_names: [caid]}\n  user: {}\n  campaign: {}",
        1,
    )
    return _load(files)


@pytest.fixture(scope="session")
def pkg_with_shared_sms_sends(pigeon_files):
    """Pigeon whose sms_sends model is marked `shared: true` (the model file's keys). sms_sends cannot
    reach user."""
    files = dict(pigeon_files)
    files["models/sms_sends.yml"] = files["models/sms_sends.yml"].rstrip("\n") + "\nshared: true\n"
    return _load(files)


READING_METRICS = (
    "delivery_rate_change: delivery_rate - previous(delivery_rate)\n"
    "eu_emails: emails_sent where account.region = 'EU'\n"
    "emails_from_sms_accounts:\n"
    "  is: emails_sent\n"
    "  for: [account with sms_sent > 1 over window]\n"
)


@pytest.fixture(scope="session")
def pkg_with_reading_metrics(pigeon_files):
    """Pigeon with metrics/reading.yml, three more metrics that read other definitions (hiding a name
    hides every metric that reads it, at any depth)."""
    files = dict(pigeon_files)
    files["metrics/reading.yml"] = READING_METRICS
    return _load(files)


@pytest.fixture(scope="session")
def pkg_with_internal_emails_sent(pigeon_files):
    """Pigeon whose emails_sent is an `internal: true` helper (never listed). delivery_rate still reads
    it (a metric may name an internal measure)."""
    files = dict(pigeon_files)
    old = "  emails_sent: count()\n"
    assert files["models/email_sends.yml"].count(old) == 1
    files["models/email_sends.yml"] = files["models/email_sends.yml"].replace(
        old, "  emails_sent:\n    is: count()\n    internal: true\n"
    )
    return _load(files)


# The email sends reach account by the package's route, and the users hold its key.
TWO_TABLE_METRICS = (
    "sms_per_account: sms_sent / accounts\n"
    "emails_per_sms: emails_sent / sms_sent\n"
    "rate_change: delivery_rate - previous(delivery_rate)\n"
    "emails_of_accounts_with_users:\n"
    "  is: emails_sent\n"
    "  for: [account with users > 0]\n"
)


@pytest.fixture(scope="session")
def pkg_with_two_table_metrics(pigeon_files):
    """Pigeon with metrics/two_tables.yml."""
    files = dict(pigeon_files)
    files["metrics/two_tables.yml"] = TWO_TABLE_METRICS
    return _load(files)


def _on_warehouse(pigeon_files, warehouse: str):
    files = dict(pigeon_files)
    assert files["package.yml"].count("warehouse: duckdb") == 1
    files["package.yml"] = files["package.yml"].replace(
        "warehouse: duckdb", f"warehouse: {warehouse}"
    )
    return _load(files)


@pytest.fixture(scope="session")
def pkg_on_postgres(pigeon_files):
    """Pigeon on PostgreSQL, whose one adapter, the ADBC one, binds parameters."""
    return _on_warehouse(pigeon_files, "postgres")


@pytest.fixture(scope="session")
def pkg_on_clickhouse(pigeon_files):
    """Pigeon on ClickHouse."""
    return _on_warehouse(pigeon_files, "clickhouse")


@pytest.fixture(scope="session")
def pkg_on_bigquery(pigeon_files):
    """Pigeon on BigQuery, whose native adapter does not bind parameters."""
    return _on_warehouse(pigeon_files, "bigquery")


# `conversion(base, converted per <entity>, within <n> <unit>)`, each operand an event count on a
# table with a `primary` key line. Pigeon has no event pair, so two tables of a user's events are
# added; the converted table alone lists `source`.
CONVERSION_MODELS = {
    "models/signups.yml": (
        "table: signups\nkeys:\n  signup_id: primary signup\n  user_id: foreign user\n"
        "clocks: [signed_up_at]\nmeasures:\n  signups: count()\n"
    ),
    "models/purchases.yml": (
        "table: purchases\nkeys:\n  purchase_id: primary purchase\n  user_id: foreign user\n"
        "clocks: [purchased_at]\ndimensions: [source]\nmeasures:\n  purchases: count()\n"
    ),
    "metrics/conversion.yml": "purchase_rate: conversion(signups, purchases per user, within 7 days)\n",
}


@pytest.fixture(scope="session")
def pkg_with_conversion(pigeon_files):
    """Pigeon with sign-ups, purchases and `purchase_rate`, a conversion of the one to the other per
    user."""
    files = dict(pigeon_files)
    assert files["graph.yml"].count("entities: [account, user, campaign]") == 1
    files["graph.yml"] = files["graph.yml"].replace(
        "entities: [account, user, campaign]",
        "entities: [account, user, campaign, signup, purchase]",
    )
    files.update(CONVERSION_MODELS)
    return _load(files)
