#!/usr/bin/env python3
"""Backfill missing CNEMC hourly files from the station history endpoint.

The live crawler only sees the current hour. This script asks
`GetAQIHistoryByConditionHis` for a specific hour and writes the result in the
same layout/schema as `src/EMC/cnemc_api.py`:

    Archive/CNEMC/YYYY-MM-DD/YYYY-MM-DDTHH.csv

It must run from a network where the history endpoint answers (GitHub Actions
works; mainland-China residential IPs get an empty array).

Example:
  python scripts/backfill_cnemc.py --start 2026-10-10 --end 2026-10-28
  python scripts/backfill_cnemc.py --start 2026-10-15 --end 2026-10-15 \
      --hours 12 --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

requests.packages.urllib3.disable_warnings()

URL = "https://air.cnemc.cn:18007/HourChangesPublish/GetAQIHistoryByConditionHis"

HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
    "Connection": "keep-alive",
    "Origin": "https://air.cnemc.cn:18007",
    "Referer": "https://air.cnemc.cn:18007/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}

COLUMNS = [
    "timepoint", "stationcode", "longitude", "latitude",
    "area", "positionname", "primarypollutant", "aqi",
    "pm10", "pm10_24h", "pm2_5", "pm2_5_24h",
    "o3", "o3_24h", "o3_8h", "o3_8h_24h",
    "no2", "no2_24h", "so2", "so2_24h",
    "co", "co_24h",
]


def timepoint_str(raw: str) -> str:
    """'2026年11月15日 00时' -> '2026-11-15T0000' (matches cnemc_api.py)."""
    return (
        raw.replace("年", "-")
        .replace("月", "-")
        .replace("日 ", "T")
        .replace("时", "00")
    )


def fetch(anchor: datetime, timeout: int = 60) -> pd.DataFrame:
    payload = {"date": anchor.strftime("%Y-%m-%d %H:00:00")}
    resp = requests.post(URL, headers=HEADERS, data=payload, verify=False, timeout=timeout)
    resp.raise_for_status()
    records = json.loads(resp.content)
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(records)
    df.columns = df.columns.map(str.lower)
    df["timepoint"] = df["timepointstr"].map(timepoint_str)
    df = df[COLUMNS]
    return df.where(df != "—", np.nan)


def parse_dates(args) -> list[date]:
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    if end < start:
        raise SystemExit("--end is before --start")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", required=True, help="YYYY-MM-DD (inclusive)")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (inclusive)")
    parser.add_argument("--hours", default="", help="Comma separated hours, e.g. 0,12,23; empty = all 24")
    parser.add_argument("--root", default=".", help="Repository root containing Archive/")
    parser.add_argument("--sleep", type=float, default=0.4, help="Seconds between requests")
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--force", action="store_true", help="Overwrite files that already exist")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and report, write nothing")
    args = parser.parse_args()

    hours = [int(h) for h in args.hours.split(",") if h.strip()] if args.hours else list(range(24))
    root = Path(args.root).resolve()
    days = parse_dates(args)

    # CNEMC timestamps are Beijing time; never ask for an hour that has not happened yet.
    now_cn = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None, minute=0, second=0, microsecond=0)

    written = skipped = future = empty = failed = 0
    rows_total = 0
    failures: list[str] = []

    for day in days:
        folder = root / "Archive" / "CNEMC" / day.isoformat()
        for hour in hours:
            stamp = f"{day.isoformat()}T{hour:02d}"
            target = folder / f"{stamp}.csv"
            if target.exists() and not args.force:
                skipped += 1
                continue

            anchor = datetime(day.year, day.month, day.day, hour)
            if anchor > now_cn:
                future += 1
                continue
            df = pd.DataFrame()
            for attempt in range(args.retries + 1):
                try:
                    df = fetch(anchor)
                    break
                except Exception as exc:  # noqa: BLE001 - report and continue
                    if attempt == args.retries:
                        failed += 1
                        failures.append(f"{stamp}: {exc}")
                        print(f"FAIL {stamp}: {exc}", flush=True)
                    else:
                        time.sleep(2 * (attempt + 1))

            if df.empty:
                if not failures or not failures[-1].startswith(stamp):
                    empty += 1
                    print(f"EMPTY {stamp}", flush=True)
                time.sleep(args.sleep)
                continue

            expected = f"{day.isoformat()}T{hour:02d}00"
            points = sorted(set(df["timepoint"].astype(str)))
            if expected not in points:
                empty += 1
                print(f"MISMATCH {stamp}: got {points[:3]}", flush=True)
                time.sleep(args.sleep)
                continue

            df = df[df["timepoint"].astype(str) == expected]
            rows_total += len(df)
            if args.dry_run:
                print(f"OK(dry) {stamp}: {len(df)} rows", flush=True)
            else:
                folder.mkdir(parents=True, exist_ok=True)
                df.to_csv(target, index=None)
                print(f"OK {stamp}: {len(df)} rows", flush=True)
            written += 1
            time.sleep(args.sleep)

    print("\n=== summary ===")
    print(f"hours processed : {len(days) * len(hours)}")
    print(f"written         : {written}")
    print(f"skipped existing: {skipped}")
    print(f"future hours    : {future}")
    print(f"empty/mismatch  : {empty}")
    print(f"failed          : {failed}")
    print(f"rows written    : {rows_total}")
    if args.dry_run:
        print("(dry run: nothing written)")

    if failed and written == 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
