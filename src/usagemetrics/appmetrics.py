"""Collect app usage data from Google Analytics 4 (GA4).

Shared between the CLI tool (getappmetrics.py) and the Azure function app.

Each value is fetched from GA4 in its own right, never derived by adding up others:
someone who uses the app on ten days, or in two countries, is still one user in the month's
total. So there is a separate report for each combination of period (day, week, month) and
breakdown (total, country), and every report is split by platform.

Uses the Data API over plain HTTPS rather than Google's client library, which has far more
dependencies.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
REPORT_URL = "https://analyticsdata.googleapis.com/v1beta/properties/{}:runReport"
PAGE_SIZE = 100_000         # the API allows up to 250,000
TIMEOUT_SECONDS = 120

# Our name -> GA4's name. To add a metric or a breakdown, add a line to METRICS or
# BREAKDOWNS, then reload past data to fill in its history. The period is appended to the
# metric name when stored.
METRICS = {
    "active_users": "activeUsers",
}
BREAKDOWNS = {
    "total": None,
    "country": "country",
}

# As GA4 spells them. Anything else in the property, such as a website, is left out.
PLATFORMS = ["Android", "iOS"]

TOTAL = "TOTAL"             # dimension_value where there is no breakdown
UNKNOWN = "Unknown"         # dimension_value where GA4 could not tell
_NOT_KNOWN_TO_GA4 = ("", "(not set)")


_UPSERT_SQL = """
INSERT INTO app_usage (period_start, metric_name, platform, dimension, dimension_value, value)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (period_start, metric_name, platform, dimension, dimension_value)
DO UPDATE SET value = EXCLUDED.value
"""


@dataclass(frozen=True)
class AppUsageRow:
    """One value destined for the app_usage table."""
    period_start: date      # first day of the day, week or month
    metric_name: str        # e.g. 'active_users_weekly'
    platform: str
    dimension: str          # a key of BREAKDOWNS
    dimension_value: str
    value: float


@dataclass(frozen=True)
class Period:
    """How to ask GA4 for one length of period, and read its answer."""
    name: str               # suffix for the metric name
    ga4_dimension: str
    align: Callable[[date], date]   # any date -> first day of the period containing it
    parse: Callable[[str], date]    # GA4's label for a period -> its first day


PERIODS = [
    Period("daily", "date",
           align=lambda day: day,
           parse=lambda text: datetime.strptime(text, "%Y%m%d").date()),
    Period("weekly", "isoYearIsoWeek",      # Monday to Sunday, e.g. '202653'
           align=lambda day: day - timedelta(days=day.weekday()),
           parse=lambda text: date.fromisocalendar(int(text[:4]), int(text[4:]), 1)),
    Period("monthly", "yearMonth",
           align=lambda day: day.replace(day=1),
           parse=lambda text: datetime.strptime(text, "%Y%m").date()),
]


def ga4_session(key_json):
    """Return an HTTP session authorised by a service account key (the JSON file's text)."""
    try:
        info = json.loads(key_json)
    except ValueError:
        # Not chained, to keep the key's text out of the logs.
        raise ValueError("the GA4 service account key is not valid JSON; in Azure, check "
                         "that the app setting's Key Vault reference resolves") from None
    credentials = service_account.Credentials.from_service_account_info(info, scopes=[SCOPE])
    return AuthorizedSession(credentials)


def nightly_start(today):
    """First day of the previous month: the nightly run re-reads from here to today."""
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def collect_app_usage(session, property_id, start):
    """Fetch every value from `start` to today, and return the AppUsageRows.

    Periods are always fetched whole, so weekly and monthly counts begin at the start of
    the week or month that contains `start`. A partial one would overwrite a correct count.
    """
    rows = []
    for period in PERIODS:
        for dimension, ga4_dimension in BREAKDOWNS.items():
            rows.extend(_collect_report(session, property_id, start, period,
                                        dimension, ga4_dimension))
    return rows


def save_app_usage(conn, rows):
    """Upsert AppUsageRows in one transaction; return the number written. Never deletes."""
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_UPSERT_SQL, [
            (r.period_start, r.metric_name, r.platform, r.dimension, r.dimension_value, r.value)
            for r in rows
        ])
    conn.commit()
    return len(rows)


def _collect_report(session, property_id, start, period, dimension, ga4_dimension):
    dimensions = [period.ga4_dimension, "platform"]
    if ga4_dimension:
        dimensions.append(ga4_dimension)
    report = run_report(session, property_id, period.align(start), dimensions,
                        list(METRICS.values()), platforms=PLATFORMS)

    values = {}
    for (period_text, platform, *breakdown), metric_values in report:
        if not breakdown:
            dimension_value = TOTAL
        elif breakdown[0] in _NOT_KNOWN_TO_GA4:
            dimension_value = UNKNOWN
        else:
            dimension_value = breakdown[0]
        for metric, value in zip(METRICS, metric_values):
            key = (period.parse(period_text), f"{metric}_{period.name}",
                   platform, dimension, dimension_value)
            # Only Unknown can occur twice, if GA4 returns both of its spellings.
            values[key] = values.get(key, 0) + value
    return [AppUsageRow(*key, value) for key, value in values.items()]


def run_report(session, property_id, start, dimensions, metrics, platforms=None):
    """Run a GA4 report from `start` to today, following pages to the end.

    Returns [(dimension values, metric values)]. Raises if any rows are missing or repeated.
    """
    body = {
        # GA4 takes 'today' in the property's own time zone.
        "dateRanges": [{"startDate": start.isoformat(), "endDate": "today"}],
        "dimensions": [{"name": name} for name in dimensions],
        "metrics": [{"name": name} for name in metrics],
        # A fixed order, so that pages neither overlap nor leave gaps.
        "orderBys": [{"dimension": {"dimensionName": name}} for name in dimensions],
        "limit": PAGE_SIZE,
    }
    if platforms:
        body["dimensionFilter"] = {"filter": {
            "fieldName": "platform", "inListFilter": {"values": platforms, "caseSensitive": True}}}

    rows = []
    while True:
        page = _post(session, property_id, body | {"offset": len(rows)})
        page_rows = page.get("rows", [])
        rows.extend(
            (tuple(d["value"] for d in row["dimensionValues"]),
             tuple(float(m["value"]) for m in row["metricValues"]))
            for row in page_rows)
        row_count = page.get("rowCount", 0)         # left out by the API when zero
        if len(rows) >= row_count or not page_rows:
            break

    if len(rows) != row_count or len({dims for dims, _ in rows}) != len(rows):
        raise RuntimeError(f"GA4 report by {dimensions} is incomplete: got {len(rows)} rows, "
                           f"expected {row_count} different ones")
    metadata = page.get("metadata", {})
    if metadata.get("subjectToThresholding"):
        logging.warning("GA4 may have withheld small counts from the report by %s", dimensions)
    if metadata.get("dataLossFromOtherRow"):
        logging.warning("GA4 merged some rows into '(other)' in the report by %s", dimensions)
    return rows


def _post(session, property_id, body):
    response = session.post(REPORT_URL.format(property_id), json=body, timeout=TIMEOUT_SECONDS)
    if response.status_code != 200:
        # The body holds Google's explanation, such as a missing permission.
        raise RuntimeError(f"GA4 request failed: HTTP {response.status_code}: {response.text}")
    return response.json()
