"""Tests for turning GA4 reports into stored data, using a stand-in for the GA4 API."""

from datetime import date

import pytest

import appmetrics
from appmetrics import AppUsageRow

PROPERTY = "123"


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code
        self.text = str(body)

    def json(self):
        return self.body


class FakeGA4:
    """Answers each report from `reports`, which maps its dimensions to a list of rows.

    A row is its dimension values followed by one metric value. Pages like the real API.
    """

    def __init__(self, reports=None, metadata=None, lose_rows=0):
        self.reports = reports or {}
        self.metadata = metadata or {}
        self.lose_rows = lose_rows      # rows counted but never returned
        self.requests = []

    def post(self, url, json, timeout):
        assert url.endswith("/properties/123:runReport")
        self.requests.append(json)
        rows = self.reports.get(tuple(d["name"] for d in json["dimensions"]), [])
        body = {"metadata": self.metadata}
        if rows:
            body["rowCount"] = len(rows)
            available = rows[:len(rows) - self.lose_rows]
            page = available[json["offset"]:json["offset"] + json["limit"]]
            if page:
                body["rows"] = [{
                    "dimensionValues": [{"value": v} for v in row[:-1]],
                    "metricValues": [{"value": row[-1]}],
                } for row in page]
        return FakeResponse(body)


def collect(ga4, start=date(2026, 11, 1)):
    return appmetrics.collect_app_usage(ga4, PROPERTY, start)


def start_dates(ga4):
    """The start date asked for, by period."""
    return {r["dimensions"][0]["name"]: r["dateRanges"][0]["startDate"] for r in ga4.requests}


def test_totals_for_each_period_and_platform():
    rows = collect(FakeGA4({
        ("date", "platform"): [["20261130", "Android", "50"], ["20261130", "iOS", "4"]],
        ("isoYearIsoWeek", "platform"): [["202649", "Android", "120"]],
        ("yearMonth", "platform"): [["202611", "Android", "300"]],
    }))
    assert rows == [
        AppUsageRow(date(2026, 11, 30), "active_users_daily", "Android", "total", "TOTAL", 50),
        AppUsageRow(date(2026, 11, 30), "active_users_daily", "iOS", "total", "TOTAL", 4),
        AppUsageRow(date(2026, 11, 30), "active_users_weekly", "Android", "total", "TOTAL", 120),
        AppUsageRow(date(2026, 11, 1), "active_users_monthly", "Android", "total", "TOTAL", 300),
    ]


@pytest.mark.parametrize("label, monday", [
    ("202648", date(2026, 11, 23)),     # within a month
    ("202640", date(2026, 9, 28)),      # crosses a month end
    ("202653", date(2026, 12, 28)),     # crosses a year end; 2026 has 53 weeks
    ("202501", date(2024, 12, 30)),     # belongs to the year after the one it starts in
])
def test_weeks_start_on_their_monday(label, monday):
    rows = collect(FakeGA4({("isoYearIsoWeek", "platform"): [[label, "iOS", "1"]]}))
    assert [r.period_start for r in rows] == [monday]


def test_countries():
    rows = collect(FakeGA4({("yearMonth", "platform", "country"): [
        ["202611", "Android", "France", "10"],
        ["202611", "Android", "United Kingdom", "200"],
        ["202611", "iOS", "United Kingdom", "3"],
    ]}))
    assert [(r.platform, r.dimension, r.dimension_value, r.value) for r in rows] == [
        ("Android", "country", "France", 10),
        ("Android", "country", "United Kingdom", 200),
        ("iOS", "country", "United Kingdom", 3),
    ]


def test_unknown_countries_are_combined_for_each_platform():
    rows = collect(FakeGA4({("yearMonth", "platform", "country"): [
        ["202611", "Android", "", "2"],
        ["202611", "Android", "(not set)", "5"],
        ["202611", "iOS", "(not set)", "1"],
    ]}))
    assert [(r.platform, r.dimension_value, r.value) for r in rows] == [
        ("Android", "Unknown", 7), ("iOS", "Unknown", 1)]


def test_no_data():
    ga4 = FakeGA4()
    assert collect(ga4) == []
    assert len(ga4.requests) == 6       # three periods, each in total and by country


def test_only_app_platforms_are_requested():
    ga4 = FakeGA4()
    collect(ga4)
    for request in ga4.requests:
        assert request["dimensionFilter"]["filter"] == {
            "fieldName": "platform",
            "inListFilter": {"values": ["Android", "iOS"], "caseSensitive": True}}


def test_start_in_mid_week_and_mid_month_fetches_whole_periods():
    ga4 = FakeGA4()
    collect(ga4, start=date(2026, 12, 17))      # a Thursday
    assert start_dates(ga4) == {
        "date": "2026-12-17", "isoYearIsoWeek": "2026-12-14", "yearMonth": "2026-12-01"}


def test_whole_first_week_is_fetched_across_a_year_end():
    ga4 = FakeGA4()
    collect(ga4, start=date(2027, 1, 1))        # a Friday
    assert start_dates(ga4)["isoYearIsoWeek"] == "2026-12-28"


def test_long_reports_are_read_page_by_page(monkeypatch):
    monkeypatch.setattr(appmetrics, "PAGE_SIZE", 2)
    ga4 = FakeGA4({("date", "platform"): [
        [f"202611{day:02}", "Android", str(day)] for day in range(1, 6)]})
    assert [r.value for r in collect(ga4)] == [1, 2, 3, 4, 5]
    assert [r["offset"] for r in ga4.requests[:3]] == [0, 2, 4]


def test_missing_rows_are_an_error(monkeypatch):
    monkeypatch.setattr(appmetrics, "PAGE_SIZE", 2)
    ga4 = FakeGA4({("date", "platform"): [
        [f"202611{day:02}", "Android", "1"] for day in range(1, 6)]}, lose_rows=1)
    with pytest.raises(RuntimeError, match="got 4 rows, expected 5"):
        collect(ga4)


def test_repeated_rows_are_an_error():
    ga4 = FakeGA4({("date", "platform"): [["20261101", "iOS", "1"], ["20261101", "iOS", "1"]]})
    with pytest.raises(RuntimeError, match="incomplete"):
        collect(ga4)


def test_error_response_gives_googles_explanation():
    class Refused:
        def post(self, *args, **kwargs):
            return FakeResponse("User does not have sufficient permissions", 403)
    with pytest.raises(RuntimeError, match="HTTP 403.*sufficient permissions"):
        collect(Refused())


@pytest.mark.parametrize("flag", ["subjectToThresholding", "dataLossFromOtherRow"])
def test_incomplete_answers_are_kept_with_a_warning(flag, caplog):
    ga4 = FakeGA4({("date", "platform"): [["20261101", "iOS", "1"]]}, metadata={flag: True})
    assert len(collect(ga4)) == 1
    assert "GA4" in caplog.text


@pytest.mark.parametrize("today, start", [
    (date(2026, 12, 27), date(2026, 11, 1)),
    (date(2027, 1, 1), date(2026, 12, 1)),
    (date(2026, 3, 31), date(2026, 2, 1)),
])
def test_nightly_run_starts_with_the_previous_month(today, start):
    assert appmetrics.nightly_start(today) == start


def test_bad_key_is_reported_without_showing_it():
    with pytest.raises(ValueError, match="not valid JSON") as error:
        appmetrics.ga4_session("SECRET")
    assert "SECRET" not in str(error.value)
    assert error.value.__suppress_context__
