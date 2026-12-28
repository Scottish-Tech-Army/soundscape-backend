#!/usr/bin/env python3
"""Fetch app usage data from GA4 and print it, without needing Azure or the database.

Runs the same code as the function app. Use it to check a new service account key, to see
which apps report to the GA4 property (--streams), or to look at the data.

Usage:
    python getappmetrics.py --property 460531655 --key-file ~/Downloads/key.json --streams
    python getappmetrics.py --property 460531655 --key-file ~/Downloads/key.json
    python getappmetrics.py --property 460531655 --key-file ~/Downloads/key.json --start 2026-01-01 --detail
"""

import argparse
from datetime import date, timedelta
from pathlib import Path

from appmetrics import collect_app_usage, ga4_session, nightly_start, run_report

STREAM_DAYS = 28


def print_streams(session, property_id):
    """List everything that reported to the property recently, whatever its platform."""
    report = run_report(session, property_id, date.today() - timedelta(days=STREAM_DAYS - 1),
                        ["platform", "streamName", "streamId"], ["activeUsers"])
    print(f"Active users in the last {STREAM_DAYS} days:\n")
    print(f"{'platform':<12}{'stream':<40}{'stream ID':<16}{'users':>8}")
    for (platform, name, stream_id), (users,) in report:
        print(f"{platform:<12}{name:<40}{stream_id:<16}{users:>8,.0f}")


def print_usage(rows, detail):
    print(f"{'period':<12}{'metric':<24}{'platform':<10}{'dimension':<11}{'value of dimension':<34}{'value':>8}")
    for r in sorted(rows, key=lambda r: (r.metric_name, r.platform, r.dimension != "total",
                                         r.period_start, -r.value)):
        if detail or r.dimension == "total":
            print(f"{r.period_start!s:<12}{r.metric_name:<24}{r.platform:<10}"
                  f"{r.dimension:<11}{r.dimension_value:<34}{r.value:>8,.0f}")
    print(f"\n{len(rows)} values fetched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--property", required=True, help="GA4 property ID (a number)")
    parser.add_argument("--key-file", required=True, type=Path,
                        help="Service account key: the JSON file downloaded from Google")
    parser.add_argument("--streams", action="store_true",
                        help="List the apps that report to the property, and stop")
    parser.add_argument("--start", type=date.fromisoformat, default=nightly_start(date.today()),
                        help="First day to fetch, as YYYY-MM-DD (default: start of last month)")
    parser.add_argument("--detail", action="store_true",
                        help="Print every value, not just the totals")
    args = parser.parse_args()

    session = ga4_session(args.key_file.read_text())
    if args.streams:
        print_streams(session, args.property)
    else:
        print_usage(collect_app_usage(session, args.property, args.start), args.detail)


if __name__ == "__main__":
    main()
