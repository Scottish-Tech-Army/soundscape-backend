"""Tests for which functions each deployment of the app switches on."""

import importlib
import sys
from datetime import date, datetime, timezone
from unittest.mock import MagicMock

import azure.functions as func
import pytest

BASE_SETTINGS = {
    "METRICS_SOURCE": "cloudflare",
    "SOURCE_RG": "rg",
    "LAW_CUSTOMER_ID": "id",
    "UAMI_CLIENT_ID": "id",
}
BACKUP_SETTINGS = {
    "BACKUP_ACCOUNT_URL": "https://example.invalid/",
    "BACKUP_CONTAINER": "dbcopies",
}
GA4_SETTINGS = {
    "GA4_PROPERTY_ID": "123",
    "GA4_SERVICE_ACCOUNT_KEY": "key",
}
READER = {"usagemetrics_timer", "usagemetrics_backfill"}


@pytest.fixture
def functions_with(monkeypatch):
    """Load function_app afresh with the given settings; return {name: function}."""
    def load(settings):
        for name in BACKUP_SETTINGS | GA4_SETTINGS:
            monkeypatch.delenv(name, raising=False)
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        for module in ("function_app", "dbbackup", "appmetrics"):
            monkeypatch.delitem(sys.modules, module, raising=False)
        module = importlib.import_module("function_app")
        return {f.get_function_name(): f.get_user_function() for f in module.app.get_functions()}
    return load


def test_android_reader_only_collects(functions_with):
    assert functions_with(BASE_SETTINGS).keys() == READER
    assert "dbbackup" not in sys.modules


def test_shared_reader_also_takes_copies(functions_with):
    assert functions_with(BASE_SETTINGS | BACKUP_SETTINGS).keys() == READER | {
        "dbbackup_timer", "dbbackup_now"}


def test_shared_reader_also_collects_app_usage(functions_with):
    assert functions_with(BASE_SETTINGS | GA4_SETTINGS).keys() == READER | {
        "appusage_timer", "appusage_backfill"}
    # Not loaded until it is needed, so that a fault in it cannot stop the other functions.
    assert "appmetrics" not in sys.modules


@pytest.fixture
def app_usage(functions_with, monkeypatch):
    """The app usage functions, with stand-ins for GA4 and the database."""
    functions = functions_with(BASE_SETTINGS | GA4_SETTINGS)
    appmetrics = importlib.import_module("appmetrics")
    mocks = MagicMock()
    mocks.collect_app_usage.return_value = ["row", "row"]
    mocks.save_app_usage.side_effect = lambda conn, rows: len(rows)
    for name in ("collect_app_usage", "ga4_session", "save_app_usage"):
        monkeypatch.setattr(appmetrics, name, getattr(mocks, name))
    monkeypatch.setattr(sys.modules["function_app"], "connect_pg", mocks.connect_pg)
    return functions, mocks


def backfill(functions, **params):
    return functions["appusage_backfill"](
        func.HttpRequest("POST", "/api/appusage", params=params, body=b""))


@pytest.mark.parametrize("params, start", [
    ({}, date(2020, 1, 1)),
    ({"start": "2026-11-15"}, date(2026, 11, 15)),
])
def test_app_usage_backfill_start(app_usage, params, start):
    functions, mocks = app_usage
    response = backfill(functions, **params)
    assert response.status_code == 200
    assert mocks.collect_app_usage.call_args.args[1:] == ("123", start)
    assert b"2 rows" in response.get_body()


def test_app_usage_backfill_rejects_a_bad_start(app_usage):
    functions, mocks = app_usage
    assert backfill(functions, start="yesterday").status_code == 400
    mocks.collect_app_usage.assert_not_called()


def test_app_usage_timer_starts_from_last_month(app_usage):
    functions, mocks = app_usage
    functions["appusage_timer"](None)
    start = mocks.collect_app_usage.call_args.args[2]
    assert start.day == 1 and 28 <= (datetime.now(timezone.utc).date() - start).days <= 62
    mocks.save_app_usage.assert_called_once()


def test_app_usage_failure_leaves_the_database_alone(app_usage):
    functions, mocks = app_usage
    mocks.collect_app_usage.side_effect = RuntimeError("GA4 request failed")
    with pytest.raises(RuntimeError):       # so that Azure records the run as failed
        functions["appusage_timer"](None)
    mocks.connect_pg.assert_not_called()
