#!/usr/bin/env python3
"""Verify a migrate_history dist/ package before publishing.

Checks per month:
  - manifest exists and is valid JSON
  - every asset referenced by the manifest exists
  - tarball SHA-256 matches the manifest
  - member count / total bytes match the manifest
  - every member path is relative, starts with Archive/<source>/, no duplicates
  - member paths carry the release month
Also prints the inventory summary (rows, coverage, overlaps, gaps).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import tarfile
from collections import Counter
from pathlib import Path

MONTH_RE = re.compile(r"(20\d{2})-(\d{2})")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_tar(path: Path, source: str, month: str, expect: dict) -> list[str]:
    errors: list[str] = []
    members = 0
    total = 0
    dupes: Counter[str] = Counter()
    prefixes: Counter[str] = Counter()
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            name = member.name
            if name.startswith("/") or ".." in Path(name).parts:
                errors.append(f"{path.name}: unsafe path {name}")
            if not name.startswith(f"Archive/{source}/"):
                errors.append(f"{path.name}: wrong prefix {name}")
            if month not in name:
                errors.append(f"{path.name}: month missing in {name}")
            parts = name.split("/")
            if len(parts) >= 3:
                prefixes["/".join(parts[:3])] += 1
            dupes[name] += 1
            members += 1
            total += member.size
    for name, count in dupes.items():
        if count > 1:
            errors.append(f"{path.name}: duplicate member {name} x{count}")
    if members != expect["files"]:
        errors.append(f"{path.name}: members {members} != manifest {expect['files']}")
    if total != expect["bytes"]:
        errors.append(f"{path.name}: bytes {total} != manifest {expect['bytes']}")
    print(f"  {source}: {members} files, {total / 1024 / 1024:.1f} MiB, {len(prefixes)} path groups")
    for prefix, count in prefixes.most_common(5):
        print(f"    {prefix}/  {count} files")
    return errors


def check_inventory(path: Path) -> None:
    print("\nInventory:")
    with path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        print("  EMPTY")
        return
    by_source: dict[str, list[dict]] = {}
    for row in rows:
        by_source.setdefault(row["source"], []).append(row)
    for source, items in by_source.items():
        months = sorted(item["month"] for item in items)
        overlap = [item for item in items if item["note"] == "overlap"]
        gaps = []
        year, mon = map(int, months[0].split("-"))
        end = tuple(map(int, months[-1].split("-")))
        while (year, mon) <= end:
            label = f"{year:04d}-{mon:02d}"
            if label not in months:
                gaps.append(label)
            mon += 1
            if mon == 13:
                year, mon = year + 1, 1
        print(f"  {source}: {len(items)} months {months[0]}..{months[-1]}, {len(overlap)} overlapping")
        if gaps:
            print(f"    gaps: {', '.join(gaps)}")
    for row in rows:
        if row["month"] == "2026-11":
            print(
                f"  2026-11 {row['source']}: archive={row['archive_files']} files/"
                f"{int(row['archive_bytes']) / 1024 / 1024:.1f} MiB, "
                f"sync={row['sync_files']} files/"
                f"{int(row['sync_bytes']) / 1024 / 1024:.1f} MiB, "
                f"preferred={row['preferred']} {row['note']}"
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", nargs="?", default="dist")
    parser.add_argument("--inventory", default="")
    args = parser.parse_args()

    dist = Path(args.dist)
    errors: list[str] = []
    month_dirs = sorted(path for path in dist.iterdir() if path.is_dir())
    if not month_dirs:
        print("no month directories; nothing to verify")
        return 0

    for month_dir in month_dirs:
        month = month_dir.name
        manifest_path = month_dir / f"manifest-{month}.json"
        if not manifest_path.is_file():
            errors.append(f"{month}: missing manifest")
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        print(f"\n=== {month} === (generated {manifest['generated_at']})")
        for source, info in manifest["sources"].items():
            asset = month_dir / info["asset"]
            if not asset.is_file():
                errors.append(f"{month}: missing asset {info['asset']}")
                continue
            size = asset.stat().st_size
            digest = sha256_file(asset)
            if digest != info["sha256"]:
                errors.append(f"{asset.name}: sha256 mismatch")
            if size > 2 * 1024**3:
                errors.append(f"{asset.name}: {size} bytes exceeds 2 GiB")
            print(f"  {asset.name}: {size / 1024 / 1024:.1f} MiB, sha256 {digest[:16]}…")
            errors += check_tar(asset, source, month, info)

    inventory = Path(args.inventory) if args.inventory else dist / "inventory.csv"
    if inventory.is_file():
        check_inventory(inventory)
    else:
        print(f"\ninventory not found at {inventory}")

    print("\nRESULT:", "FAIL" if errors else "PASS")
    for error in errors:
        print("  -", error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
