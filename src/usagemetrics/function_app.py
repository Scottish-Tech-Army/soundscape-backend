import logging
import os
from datetime import date, datetime, timezone

import azure.functions as func
from azure.identity import ManagedIdentityCredential

from usagemetrics import collect_rows, connect_pg, logs_client, upsert_rows, window_days

app = func.FunctionApp()

# Source parametrisation + behaviour, all from app settings (see metricsdb.bicep).
SOURCE              = os.environ["METRICS_SOURCE"]            # 'frontdoor' | 'cloudflare'
SOURCE_RG           = os.environ["SOURCE_RG"]                 # RG name written into the source_rg label
WORKSPACE_ID        = os.environ["LAW_CUSTOMER_ID"]           # Log Analytics workspace GUID
UAMI_CLIENT_ID      = os.environ["UAMI_CLIENT_ID"]            # identity for LA read + PG write
SESSION_TIMEOUT     = int(os.environ.get("SESSION_TIMEOUT_MINUTES", "30"))
NIGHTLY_WINDOW_DAYS = float(os.environ.get("NIGHTLY_WINDOW_DAYS", "2"))
BACKFILL_WINDOW_DAYS = float(os.environ.get("BACKFILL_WINDOW_DAYS", "30"))
TRIGGER_SCHEDULE    = os.environ.get("TRIGGER_SCHEDULE", "0 3 * * *")

# Database copies. Only the shared reader has this setting, so only it takes copies.
BACKUP_ACCOUNT_URL  = os.environ.get("BACKUP_ACCOUNT_URL")    # storage account blob endpoint

# App usage from Google Analytics. Again, only the shared reader has this setting.
GA4_PROPERTY_ID     = os.environ.get("GA4_PROPERTY_ID")


def _ingest(days):
    """Query the trailing `days`-day window and upsert. Returns (start, end, row_count)."""
    credential = ManagedIdentityCredential(client_id=UAMI_CLIENT_ID)
    start, end = window_days(days)
    rows = collect_rows(SOURCE, logs_client(credential), WORKSPACE_ID,
                        SOURCE_RG, start, end, SESSION_TIMEOUT)
    with connect_pg(credential) as conn:
        written = upsert_rows(conn, rows)
    return start, end, written


@app.timer_trigger(schedule=TRIGGER_SCHEDULE, arg_name="timer")
def usagemetrics_timer(timer: func.TimerRequest):
    """Nightly: re-query a trailing window (comfortably wider than the session timeout and
    any late-log arrival) and upsert. The most recent hours are re-covered and corrected
    on each run, which the upsert handles."""
    start, end, written = _ingest(NIGHTLY_WINDOW_DAYS)
    logging.info("usagemetrics(%s): upserted %d rows for %s–%s", SOURCE, written, start, end)


@app.route(route="backfill", auth_level=func.AuthLevel.FUNCTION)
def usagemetrics_backfill(req: func.HttpRequest) -> func.HttpResponse:
    """On-demand backfill over a wider window (default BACKFILL_WINDOW_DAYS, ~LA retention).
    Same upsert path as the timer; used on first deploy to populate history.
    Optional ?days=N overrides the window."""
    try:
        days = float(req.params.get("days", BACKFILL_WINDOW_DAYS))
    except ValueError:
        return func.HttpResponse("invalid 'days' parameter\n", status_code=400)
    start, end, written = _ingest(days)
    logging.info("usagemetrics(%s) backfill: upserted %d rows for %s–%s", SOURCE, written, start, end)
    return func.HttpResponse(
        f"usagemetrics({SOURCE}): upserted {written} rows for {start}–{end}\n"
    )


if BACKUP_ACCOUNT_URL:
    from azure.storage.blob import ContainerClient

    from dbbackup import ensure_recent_copy, take_copy

    BACKUP_CONTAINER = os.environ["BACKUP_CONTAINER"]
    BACKUP_SCHEDULE  = os.environ.get("BACKUP_SCHEDULE", "0 4 * * *")
    BACKUP_INTERVAL_DAYS = int(os.environ.get("BACKUP_INTERVAL_DAYS", "7"))

    def _backup_container(credential):
        return ContainerClient(BACKUP_ACCOUNT_URL, BACKUP_CONTAINER, credential=credential)

    @app.timer_trigger(schedule=BACKUP_SCHEDULE, arg_name="timer")
    def dbbackup_timer(timer: func.TimerRequest):
        """Daily: take a copy of the database if the newest is BACKUP_INTERVAL_DAYS old."""
        credential = ManagedIdentityCredential(client_id=UAMI_CLIENT_ID)
        with _backup_container(credential) as container:
            newest, taken = ensure_recent_copy(
                lambda: connect_pg(credential), container, datetime.now(timezone.utc),
                BACKUP_INTERVAL_DAYS)
        # The db-copy-alert rule in templates/metricsdb.bicep looks for this line by its
        # opening text and this function's name, and fires when it stops appearing. Keep
        # them in step.
        logging.info("DBBACKUP OK: newest copy is from %s (%s)",
                     newest, "taken now" if taken else "no new copy due")

    @app.route(route="dbbackup", auth_level=func.AuthLevel.FUNCTION, methods=["POST"])
    def dbbackup_now(req: func.HttpRequest) -> func.HttpResponse:
        """On demand: take a copy now, whatever the age of the last one."""
        credential = ManagedIdentityCredential(client_id=UAMI_CLIENT_ID)
        with _backup_container(credential) as container, connect_pg(credential) as conn:
            folder, counts = take_copy(conn, container, datetime.now(timezone.utc))
        logging.info("dbbackup on demand: took copy %s: %s", folder, counts)
        return func.HttpResponse(f"dbbackup: took copy {folder}: {counts}\n")


if GA4_PROPERTY_ID:
    APP_USAGE_SCHEDULE = "30 3 * * *"           # before the daily check for a database copy
    EARLIEST_APP_USAGE = date(2020, 1, 1)       # earlier than any data we expect

    def _ingest_app_usage(start):
        """Fetch app usage from `start` (None means the start of last month) to today, and
        upsert it. Returns (start date used, row count)."""
        # Imported here so that a fault in Google's libraries cannot stop the other functions.
        from appmetrics import collect_app_usage, ga4_session, nightly_start, save_app_usage

        start = start or nightly_start(datetime.now(timezone.utc).date())
        # Fetch everything before connecting, so that a failure leaves stored data alone.
        rows = collect_app_usage(ga4_session(os.environ["GA4_SERVICE_ACCOUNT_KEY"]),
                                 GA4_PROPERTY_ID, start)
        with connect_pg(ManagedIdentityCredential(client_id=UAMI_CLIENT_ID)) as conn:
            return start, save_app_usage(conn, rows)

    @app.timer_trigger(schedule=APP_USAGE_SCHEDULE, arg_name="timer")
    def appusage_timer(timer: func.TimerRequest):
        """Nightly: re-read this month and last month, as GA4 goes on revising recent data."""
        start, written = _ingest_app_usage(None)
        logging.info("appusage: upserted %d rows from %s onwards", written, start)

    @app.route(route="appusage", auth_level=func.AuthLevel.FUNCTION, methods=["POST"])
    def appusage_backfill(req: func.HttpRequest) -> func.HttpResponse:
        """On demand: load all past data, or from ?start=YYYY-MM-DD onwards."""
        try:
            text = req.params.get("start")
            start = EARLIEST_APP_USAGE if text is None else date.fromisoformat(text)
        except ValueError:
            return func.HttpResponse("invalid 'start' parameter: use YYYY-MM-DD\n", status_code=400)
        start, written = _ingest_app_usage(start)
        logging.info("appusage backfill: upserted %d rows from %s onwards", written, start)
        return func.HttpResponse(f"appusage: upserted {written} rows from {start} onwards\n")
