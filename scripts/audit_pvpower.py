#!/usr/bin/env python3
"""Audit recent PVPower day files and refetch the ones that lost daylight data.

The GLC export only contains daylight samples (roughly 06:00-18:30), so every
night row is empty by design. This audit therefore ignores leading/trailing
empty rows and only flags:

  * a missing day file, or a file with no values at all;
  * an interior gap of 30 minutes or more;
  * a daylight span that starts or ends far from the window's median.

Flagged days are refetched through the same history interface in one Playwright
session, and a file is only overwritten when the refetch is strictly better.

Example:
  python scripts/audit_pvpower.py --days 30 --dry-run
  python scripts/audit_pvpower.py --days 30
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "Energy"))

import api_PVPower_HZ as pv  # noqa: E402


def load_day(path: Path):
    """Read one archived day file, or None when it does not exist."""
    if not path.exists():
        return None
    return pd.read_csv(path, index_col=0, parse_dates=True)


def metrics(df):
    """Summarize one day: value count, daylight span, longest interior gap."""
    if df is None or df.empty:
        return None
    valid = df.notna().all(axis=1)
    if not valid.any():
        return {"count": 0, "first": None, "last": None, "gap_bins": 0}
    idx = df.index[valid]
    first, last = idx[0], idx[-1]
    longest = current = 0
    for ok in valid.loc[first:last].tolist():
        current = 0 if ok else current + 1
        longest = max(longest, current)
    return {"count": int(valid.sum()), "first": first, "last": last, "gap_bins": longest}


def minute_of_day(ts):
    """Clock position of a timestamp, so days can be compared with each other."""
    return ts.hour * 60 + ts.minute


def broken_reason(m, med_first, med_last, tol_min=30, gap_bins=2):
    """Return why a day needs a refetch, or None when it looks healthy."""
    if m is None:
        return "missing file"
    if m["count"] == 0:
        return "no values"
    if m["gap_bins"] >= gap_bins:
        return f"interior gap {m['gap_bins'] * 15}min"
    if med_first is not None and minute_of_day(m["first"]) - med_first > tol_min:
        return "starts late"
    if med_last is not None and med_last - minute_of_day(m["last"]) > tol_min:
        return "ends early"
    return None


def better(new, old):
    """A refetch wins only when it adds values or extends the day."""
    if new is None or new["count"] == 0:
        return False
    if old is None or old["count"] == 0:
        return True
    if new["count"] != old["count"]:
        return new["count"] > old["count"]
    return new["last"] > old["last"]


def parse_args():
    parser = argparse.ArgumentParser(description="Audit and refetch recent PVPower days.")
    parser.add_argument("--days", type=int, default=30, help="How many completed days to scan")
    parser.add_argument("--root", default=str(ROOT), help="Repository root containing Archive/")
    parser.add_argument("--tol", type=int, default=30, help="Minutes of span drift tolerated")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and report, write nothing")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    pv.setup_logging()
    root = Path(args.root).resolve()
    today = pd.Timestamp.now(tz=pv.LOCAL_TZ).tz_localize(None).normalize()
    days = [today - pd.Timedelta(days=offset) for offset in range(args.days, 0, -1)]

    paths = {
        day: root / "Archive" / "PVPower" / day.strftime("%Y-%m") / f"HZ_{day:%Y-%m-%d}.csv"
        for day in days
    }
    current = {day: metrics(load_day(path)) for day, path in paths.items()}

    usable = [m for m in current.values() if m and m["count"] > 0]
    med_first = pd.Series([minute_of_day(m["first"]) for m in usable]).median() if usable else None
    med_last = pd.Series([minute_of_day(m["last"]) for m in usable]).median() if usable else None
    if med_first is None:
        logging.info("median daylight span: no usable days")
    else:
        logging.info(
            "median daylight span: %02d:%02d -> %02d:%02d",
            *(divmod(int(med_first), 60) + divmod(int(med_last), 60)),
        )

    flagged = []
    for day in days:
        reason = broken_reason(current[day], med_first, med_last, tol_min=args.tol)
        if reason:
            flagged.append((day, reason))
            span = "none" if current[day] is None else (
                f"{current[day]['count']} pts, {current[day]['first']} -> {current[day]['last']}"
            )
            logging.info("BROKEN %s: %s (%s)", day.date(), reason, span)

    logging.info("scanned %d days, %d need a refetch", len(days), len(flagged))
    if not flagged:
        return 0

    template = pv.capture_add_chart_request(
        os.getenv("GLC_WEB_URL") or os.getenv("glc_web_url"),
        os.getenv("GLC_USR") or os.getenv("glc_usr"),
        os.getenv("GLC_PWD") or os.getenv("glc_pwd"),
        headless=True,
    )

    fixed = failed = kept = 0
    for day, reason in flagged:
        cur_date = day.strftime("%Y-%m-%d")
        try:
            new_df = pv.download_day(template, cur_date)
        except Exception as exc:  # noqa: BLE001 - report and continue
            failed += 1
            logging.error("FAIL %s (%s): %s", cur_date, reason, exc)
            continue

        new = metrics(new_df)
        old = current[day]
        if not better(new, old):
            kept += 1
            logging.info(
                "KEPT %s (%s): refetch not better (old=%s, new=%s)",
                cur_date, reason,
                "none" if old is None else old["count"],
                "none" if new is None else new["count"],
            )
            continue

        if args.dry_run:
            fixed += 1
            logging.info(
                "WOULD FIX %s (%s): %s -> %s pts",
                cur_date, reason,
                "none" if old is None else old["count"], new["count"],
            )
            continue

        path = paths[day]
        path.parent.mkdir(parents=True, exist_ok=True)
        new_df.to_csv(path, index=True, encoding="utf-8-sig")
        fixed += 1
        logging.info("FIXED %s (%s): %s pts", cur_date, reason, new["count"])

    logging.info(
        "summary: flagged=%d fixed=%d kept=%d failed=%d%s",
        len(flagged), fixed, kept, failed, " (dry run: nothing written)" if args.dry_run else "",
    )
    return 1 if failed and fixed == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
