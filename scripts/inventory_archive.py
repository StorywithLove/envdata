#!/usr/bin/env python3
"""Inventory monthly coverage of envdata-archive and envdata-sync.

Usage:
  python inventory_archive.py \
    --archive-dir sources/envdata-archive \
    --sync-dir sources/envdata-sync \
    --out dist/inventory.csv
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import defaultdict
from pathlib import Path

MONTH_RE = re.compile(r"(20\d{2})-(\d{2})")
SOURCES = ("CNEMC", "ZJEMC", "PVPower", "Himawari")


def scan_source(root: Path, source: str) -> dict[str, list[int]]:
    """Return {YYYY-MM: [file_count, total_bytes]} for one source."""
    base = root / "Archive" / source
    stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    if not base.is_dir():
        return stats

    for path in base.rglob("*"):
        if not path.is_file():
            continue
        match = MONTH_RE.search(path.relative_to(base).as_posix())
        if not match:
            continue
        month = f"{match.group(1)}-{match.group(2)}"
        stats[month][0] += 1
        try:
            stats[month][1] += path.stat().st_size
        except OSError:
            pass
    return stats


def iter_months(start: str, end: str):
    year, month = map(int, start.split("-"))
    end_year, end_month = map(int, end.split("-"))
    while (year, month) <= (end_year, end_month):
        yield f"{year:04d}-{month:02d}"
        month += 1
        if month == 13:
            year += 1
            month = 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-dir", default="", help="Optional legacy archive checkout")
    parser.add_argument("--sync-dir", required=True)
    parser.add_argument("--out", default="inventory.csv")
    args = parser.parse_args()

    archive_root = Path(args.archive_dir) if args.archive_dir else None
    sync_root = Path(args.sync_dir)
    rows: list[list[object]] = []

    for source in SOURCES:
        archive = scan_source(archive_root, source) if archive_root else {}
        sync = scan_source(sync_root, source)
        months = sorted(set(archive) | set(sync))
        if not months:
            print(f"{source}: no data")
            continue

        for month in months:
            af, ab = archive.get(month, [0, 0])
            sf, sb = sync.get(month, [0, 0])
            if af and sf:
                # Archive is the validated copy; only switch to sync when it
                # clearly has more files for the same month.
                preferred = "archive" if af >= sf else "sync"
                note = "overlap"
            elif af:
                preferred = "archive"
                note = ""
            else:
                preferred = "sync"
                note = ""
            rows.append([source, month, af, ab, sf, sb, preferred, note])

        missing = [
            month
            for month in iter_months(months[0], months[-1])
            if month not in archive and month not in sync
        ]
        span = f"{months[0]}..{months[-1]}"
        gap_text = f"; gaps: {', '.join(missing)}" if missing else ""
        print(f"{source}: {len(months)} months ({span}){gap_text}")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "source",
                "month",
                "archive_files",
                "archive_bytes",
                "sync_files",
                "sync_bytes",
                "preferred",
                "note",
            ]
        )
        writer.writerows(rows)

    print(f"wrote {args.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
