#!/usr/bin/env python3
"""Package monthly archives from this repository and publish one release per month.

Run it from a checkout of StorywithLove/envdata; the data source is
Archive/<source>/. Existing releases are skipped unless --clobber is passed.

Example:
  python migrate_history.py \
    --sync-dir . \
    --repo StorywithLove/envdata \
    --out-dir dist \
    --through 2026-11 \
    --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path

MONTH_RE = re.compile(r"(20\d{2})-(\d{2})")
SOURCES = ("CNEMC", "ZJEMC", "PVPower", "Himawari")
TWO_GIB = 2 * 1024**3


def month_from_path(path: Path) -> str | None:
    match = MONTH_RE.search(path.as_posix())
    return f"{match.group(1)}-{match.group(2)}" if match else None


def index_source(root: Path, source: str) -> dict[str, dict[str, Path]]:
    """Return {month: {relative_path: absolute_path}} for one source.

    Walk the source tree once; packaging many months must not re-walk the
    multi-gigabyte archive for every month.
    """
    base = root / "Archive" / source
    index: dict[str, dict[str, Path]] = {}
    if not base.is_dir():
        return index

    for path in base.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        month = month_from_path(Path(rel))
        if month:
            index.setdefault(month, {})[rel] = path
    return index


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_head(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def run_gh(args: list[str], dry_run: bool) -> None:
    printable = "gh " + " ".join(args)
    if dry_run:
        print(f"[dry-run] {printable}")
        return
    subprocess.run(["gh", *args], check=True)


def release_exists(repo: str, tag: str) -> bool:
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def build_release_notes(month: str, manifest: dict) -> str:
    lines = [f"Monthly archive for {month}.", "", "| Source | Files | Size | SHA-256 |", "|---|---:|---:|---|"]
    for source, info in manifest["sources"].items():
        lines.append(
            f"| {source} | {info['files']} | {info['bytes'] / 1024 / 1024:.1f} MiB | "
            f"`{info['sha256'][:16]}…` |"
        )
    lines += [
        "",
        f"Source commits: `envdata-archive@{manifest['source_commits'].get('envdata-archive', 'n/a')[:12]}`, "
        f"`envdata@{manifest['source_commits'].get('envdata', 'n/a')[:12]}`",
        "",
        "Assets are tar.gz files rooted at `Archive/<source>/`.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-dir", default="", help="Optional legacy archive checkout")
    parser.add_argument("--sync-dir", required=True)
    parser.add_argument("--out-dir", default="dist")
    parser.add_argument("--repo", default="StorywithLove/envdata")
    parser.add_argument("--months", default="", help="Space/comma separated YYYY-MM; empty = auto")
    parser.add_argument("--through", default="", help="Only process months <= YYYY-MM (e.g. 2026-11)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--latest", action="store_true", help="Mark the newest month as latest")
    parser.add_argument("--clobber", action="store_true", help="Re-upload assets for existing releases")
    args = parser.parse_args()

    archive_root = Path(args.archive_dir) if args.archive_dir else None
    sync_root = Path(args.sync_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if archive_root:
        archive_index = {source: index_source(archive_root, source) for source in SOURCES}
    else:
        archive_index = {source: {} for source in SOURCES}
    sync_index = {source: index_source(sync_root, source) for source in SOURCES}

    months = [item for item in re.split(r"[\s,]+", args.months.strip()) if item]
    if not months:
        found = set()
        for index in (archive_index, sync_index):
            for source in SOURCES:
                found.update(index[source])
        months = sorted(found)
    if not months:
        raise SystemExit("No months found. Pass --months YYYY-MM.")
    if args.through:
        months = [month for month in months if month <= args.through]
    if not months:
        raise SystemExit("No months left after --through filter.")

    commits = {"envdata": git_head(sync_root)}
    if archive_root:
        commits["envdata-archive"] = git_head(archive_root)

    published_months: list[str] = []
    for month in months:
        print(f"\n=== {month} ===")
        tag = f"data-{month}"
        exists = release_exists(args.repo, tag)
        if exists and not args.clobber:
            print(f"  {tag} exists, skip (use --clobber to re-upload)")
            continue
        month_dir = out_dir / month
        month_dir.mkdir(parents=True, exist_ok=True)
        manifest: dict = {
            "month": month,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source_commits": commits,
            "sources": {},
        }
        assets: list[Path] = []

        for source in SOURCES:
            # Archive wins on duplicate paths; sync fills missing files only.
            selected = dict(archive_index[source].get(month, {}))
            for rel, path in sync_index[source].get(month, {}).items():
                selected.setdefault(rel, path)
            if not selected:
                continue

            tar_path = month_dir / f"{source}-{month}.tar.gz"
            total_bytes = 0
            with tarfile.open(tar_path, "w:gz", compresslevel=6) as tar:
                for rel in sorted(selected):
                    path = selected[rel]
                    tar.add(path, arcname=rel)
                    total_bytes += path.stat().st_size

            if tar_path.stat().st_size > TWO_GIB:
                raise SystemExit(f"{tar_path} exceeds GitHub's 2 GiB asset limit")

            info = {
                "files": len(selected),
                "bytes": total_bytes,
                "asset": tar_path.name,
                "sha256": sha256_file(tar_path),
            }
            manifest["sources"][source] = info
            assets.append(tar_path)
            print(f"  {source}: {info['files']} files, {total_bytes / 1024 / 1024:.1f} MiB -> {tar_path.name}")

        if not manifest["sources"]:
            print("  no data, skip")
            continue
        published_months.append(month)

        manifest_path = month_dir / f"manifest-{month}.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        notes_path = month_dir / f"notes-{month}.md"
        notes_path.write_text(build_release_notes(month, manifest), encoding="utf-8")
        assets.append(manifest_path)

        title = f"Data archive {month}"
        if exists:
            run_gh(["release", "upload", tag, *map(str, assets), "--repo", args.repo, "--clobber"], args.dry_run)
            run_gh(["release", "edit", tag, "--repo", args.repo, "--notes-file", str(notes_path)], args.dry_run)
        else:
            run_gh(
                [
                    "release",
                    "create",
                    tag,
                    *map(str, assets),
                    "--repo",
                    args.repo,
                    "--title",
                    title,
                    "--notes-file",
                    str(notes_path),
                ],
                args.dry_run,
            )

    if args.latest and published_months:
        newest = published_months[-1]
        run_gh(["release", "edit", f"data-{newest}", "--repo", args.repo, "--latest"], args.dry_run)

    print("\nDone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
