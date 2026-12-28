"""Copy the metrics database to blob storage, outside the database server.

Each copy is one folder in the container, named by its UTC start time:

    2026-12-27T040000Z/usage_metrics.csv.gz    one gzipped CSV per table, with a header
    2026-12-27T040000Z/manifest.json           row count of each table; written last

A folder with no manifest is an incomplete copy, and is ignored. Old copies are deleted
by a lifecycle rule on the storage account (see templates/metricsdb.bicep), not here.

scripts/metricsrestore.sh loads a copy back, so changes to the layout must be made there
too.
"""

import gzip
import json
import tempfile
from datetime import datetime, timedelta

import psycopg
from psycopg import sql

COPY_NAME_FORMAT = "%Y-%m-%dT%H%M%SZ"
MANIFEST = "manifest.json"

# pg_class rather than information_schema.tables, which silently leaves out tables that
# this role may not read. A table we cannot read must fail the copy, not vanish from it.
_TABLES_SQL = """
SELECT c.relname
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY c.relname
"""


def newest_complete_copy(container):
    """Return the start time of the newest copy that has a manifest, or None."""
    times = []
    for name in container.list_blob_names():
        folder, _, filename = name.partition("/")
        if filename == MANIFEST:
            times.append(datetime.strptime(folder + "+0000", COPY_NAME_FORMAT + "%z"))
    return max(times, default=None)


def copy_is_due(newest, now, interval_days):
    """True if there is no copy, or the newest is dated `interval_days` or more ago.

    Compares calendar dates, not times. Otherwise a check that ran slightly earlier in the
    day than the last copy's would find it not quite old enough, and wait another day.
    """
    return newest is None or now.date() - newest.date() >= timedelta(days=interval_days)


def take_copy(conn, container, now):
    """Copy every table to a new folder and return (folder name, {table: row count})."""
    folder = now.strftime(COPY_NAME_FORMAT)
    # One read-only snapshot, so that the tables and the counts are all consistent.
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    counts = {}
    with conn.transaction(), conn.cursor() as cur:
        tables = [row[0] for row in cur.execute(_TABLES_SQL).fetchall()]
        if not tables:
            raise RuntimeError("no tables found to copy")
        for table in tables:
            counts[table] = _copy_table(cur, container, folder, table)

    manifest = {"created": now.isoformat(), "tables": counts}
    container.upload_blob(f"{folder}/{MANIFEST}", json.dumps(manifest, indent=2))
    return folder, counts


def _copy_table(cur, container, folder, table):
    """Upload one table as gzipped CSV and return its row count."""
    table_id = sql.Identifier("public", table)
    expected = cur.execute(sql.SQL("SELECT count(*) FROM {}").format(table_id)).fetchone()[0]

    with tempfile.TemporaryFile() as tmp:
        with gzip.open(tmp, "wb") as gz:
            copy_sql = sql.SQL("COPY {} TO STDOUT WITH (FORMAT csv, HEADER)").format(table_id)
            with cur.copy(copy_sql) as copy:
                for block in copy:
                    gz.write(block)
        if cur.rowcount != expected:
            raise RuntimeError(f"{table}: exported {cur.rowcount} rows, expected {expected}")
        tmp.seek(0)
        container.upload_blob(f"{folder}/{table}.csv.gz", tmp)
    return expected


def ensure_recent_copy(connect, container, now, interval_days):
    """Take a copy if one is due. Returns (start time of the newest copy, whether taken).

    `connect` is called only when a copy is needed.
    """
    newest = newest_complete_copy(container)
    if not copy_is_due(newest, now, interval_days):
        return newest, False
    with connect() as conn:
        take_copy(conn, container, now)
    return now, True
