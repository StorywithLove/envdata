#!/usr/bin/env python3
"""Delete Archive months outside the retention window.

Default is a dry run; pass --apply to delete. Keeps the most recent N calendar
months (current month included). Run only after the month's release has been
published and verified, so the release is the copy of record.
"""

from __future__ import annotations

import argparse
import re
import shutil
from datetime import date
from pathlib import Path

DATE_DIR_RE = re.compile(r"^20\d{2}-\d{2}-\d{2}$")
MONTH_DIR_RE = re.compile(r"^20\d{2}-\d{2}$")
PV_FILE_RE = re.compile(r"^HZ_(20\d{2}-\d{2})-\d{2}\.csv$")


def keep_months(today: date, count: int) -> set[str]:
    months: set[str] = set()
    year, month = today.year, today.month
    for _ in range(count):
        months.add(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return months


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--keep-months", type=int, default=12)
    parser.add_argument("--today", default="", help="YYYY-MM-DD; for dry-run tests")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.keep_months < 1:
        raise SystemExit("--keep-months must be >= 1")

    root = Path(args.root).resolve()
    archive = root / "Archive"
    if not archive.is_dir():
        raise SystemExit(f"Archive not found under {root}")

    today = date.fromisoformat(args.today) if args.today else date.today()
    keep = keep_months(today, args.keep_months)

    deleted_dirs = deleted_files = kept = 0
    deleted_bytes = 0

    def drop_dir(path: Path) -> None:
        nonlocal deleted_dirs, deleted_bytes
        deleted_bytes += sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        deleted_dirs += 1
        if args.apply:
            shutil.rmtree(path)

    def drop_file(path: Path) -> None:
        nonlocal deleted_files, deleted_bytes
        deleted_bytes += path.stat().st_size
        deleted_files += 1
        if args.apply:
            path.unlink()

    for source in ("CNEMC", "ZJEMC"):
        base = archive / source
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.is_dir() and DATE_DIR_RE.match(child.name):
                if child.name[:7] in keep:
                    kept += 1
                else:
                    drop_dir(child)

    pv = archive / "PVPower"
    if pv.is_dir():
        for child in sorted(pv.iterdir()):
            if child.is_dir() and MONTH_DIR_RE.match(child.name):
                if child.name in keep:
                    kept += 1
                else:
                    drop_dir(child)
            elif child.is_file():
                match = PV_FILE_RE.match(child.name)
                if match and match.group(1) not in keep:
                    drop_file(child)

    mode = "deleted" if args.apply else "would delete"
    print(f"keep months: {', '.join(sorted(keep))}")
    print(f"{mode}: {deleted_dirs} dirs, {deleted_files} files, {deleted_bytes / 1024 / 1024:.1f} MiB")
    print(f"kept: {kept} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
