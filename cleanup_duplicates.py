# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026-present ROCKNIX (https://github.com/ROCKNIX)

import argparse
import os
import re
import sys
import requests
from datetime import datetime
from collections import defaultdict

DEFAULT_REPO = "ROCKNIX/distribution-sources"
REPO_SLUG = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO)
if "/" in REPO_SLUG:
    OWNER, REPO = REPO_SLUG.split("/", 1)
else:
    OWNER, REPO = DEFAULT_REPO.split("/")

TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
headers = {"Authorization": f"token {TOKEN}"} if TOKEN else {}

API_ROOT = f"https://api.github.com/repos/{OWNER}/{REPO}"
TIMEOUT = 30
PER_PAGE = 100

# ── Helpers ───────────────────────────────────────────────────────────────────

def fmt_date(iso: str) -> str:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")

def parse_version(name: str):
    """Returns a version tuple for comparison, e.g. (0, 29, 2)"""
    parts = re.findall(r"\d+", name)
    return tuple(int(x) for x in parts) if parts else (0,)

def strip_version(name: str) -> str:
    """
    Extracts the base package name without version and extension.
    cbindgen-0.29.0.tar.gz  →  cbindgen
    app-windows-x64-1.2.3.zip  →  app-windows-x64
    """
    # Strip extensions (.tar.gz, .zip, .exe, .msi, .AppImage, …)
    stem = re.sub(r"(\.(tar\.(gz|bz2|xz|zst)|zip|exe|msi|dmg|pkg|deb|rpm|AppImage|whl|tgz))$",
                  "", name, flags=re.IGNORECASE)
    # Repeat: strip semver and short/full git hashes from the end of the name
    while True:
        prev = stem
        stem = re.sub(r"[-_][0-9a-f]{7,40}$", "", stem, flags=re.IGNORECASE)
        stem = re.sub(r"[-_]v?\d+[\d.\-_]*$", "", stem)
        if stem == prev:
            break
    return stem.lower()

def release_dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))

def asset_sort_key(asset: dict):
    return (release_dt(asset["release_date"]), parse_version(asset["name"]))

def newest_asset(assets: list[dict]) -> dict:
    return max(assets, key=asset_sort_key)

def oldest_asset(assets: list[dict]) -> dict:
    return min(assets, key=asset_sort_key)

# ── API ───────────────────────────────────────────────────────────────────────

def fetch_releases() -> list[dict]:
    """Fetch all releases from the repository, page by page."""
    releases: list[dict] = []
    page = 1
    while True:
        url = f"{API_ROOT}/releases?per_page={PER_PAGE}&page={page}"
        try:
            resp = requests.get(url, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as e:
            print(f"API error: network problem – {e}")
            sys.exit(1)

        if resp.status_code != 200:
            message = None
            try:
                message = resp.json().get("message")
            except ValueError:
                pass
            print(f"API error: HTTP {resp.status_code} – {message or resp.text[:200]}")
            sys.exit(1)

        try:
            data = resp.json()
        except ValueError:
            print(f"API error: invalid JSON response (HTTP {resp.status_code})")
            sys.exit(1)

        if not isinstance(data, list):
            print(f"API error: unexpected response – {data}")
            sys.exit(1)

        releases.extend(data)
        if len(data) < PER_PAGE:
            break
        page += 1

    return releases

# ── Collect all assets from all releases ─────────────────────────────────────

def collect_assets(releases: list[dict]) -> list[dict]:
    all_assets: list[dict] = []
    for release in releases:
        for asset in release["assets"]:
            all_assets.append({
                "release_tag":  release["tag_name"],
                "release_date": release["published_at"],
                "name":         asset["name"],
                "id":           asset["id"],
                "downloads":    asset["download_count"],
                "updated_at":   asset["updated_at"],
                "base":         strip_version(asset["name"]),
            })
    return all_assets

# ── Group by base name ────────────────────────────────────────────────────────

def group_duplicates(all_assets: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for asset in all_assets:
        groups[asset["base"]].append(asset)

    # Keep only groups with more than one file (version duplicates)
    return {
        base: sorted(assets, key=asset_sort_key)
        for base, assets in groups.items()
        if len(assets) > 1
    }

# ── Display ───────────────────────────────────────────────────────────────────

def print_report(duplicates: dict[str, list[dict]], all_assets: list[dict]) -> str:
    """Print the report and return a one-line summary (used for the step summary)."""
    # Sort groups by total downloads (descending)
    sorted_groups = sorted(
        duplicates.items(),
        key=lambda kv: sum(a["downloads"] for a in kv[1]),
        reverse=True,
    )

    col_name     = 45
    col_release  = 12
    col_date     = 18
    col_dl       = 10

    header_line = (
        f"{'File':<{col_name}} "
        f"{'Release':<{col_release}} "
        f"{'Release date':<{col_date}} "
        f"{'Downloads':>{col_dl}}"
    )
    separator = "─" * len(header_line)

    print(f"\nFound {len(duplicates)} packages with multiple versions:\n")

    for base, assets in sorted_groups:
        total_dl   = sum(a["downloads"] for a in assets)
        newest     = newest_asset(assets)
        oldest     = oldest_asset(assets)
        dl_newest  = newest["downloads"]
        dl_oldest  = sum(a["downloads"] for a in assets if a is not newest)

        print(separator)
        print(f"📦  {base}   ({len(assets)} versions, {total_dl:,} downloads total)")
        print(f"    ↳ oldest: {oldest['name']}  →  newest: {newest['name']}")
        print(f"    ↳ downloads of older versions: {dl_oldest:,}  |  newest: {dl_newest:,}")
        print()
        print(header_line)

        for asset in assets:
            tag   = asset["release_tag"]
            date  = fmt_date(asset["release_date"])
            dl    = asset["downloads"]
            name  = asset["name"]
            flag  = " ✅ (newest)" if asset is newest else ""
            print(
                f"  {name:<{col_name}} "
                f"{tag:<{col_release}} "
                f"{date:<{col_date}} "
                f"{dl:>{col_dl},}"
                f"{flag}"
            )

    print(separator)
    summary = (f"{len(duplicates)} duplicate groups, "
               f"{sum(len(v) for v in duplicates.values())} files, "
               f"{sum(a['downloads'] for a in all_assets):,} downloads total.")
    print(f"\nSummary: {summary}\n")
    return summary

# ── Delete old duplicates ─────────────────────────────────────────────────────

def delete_old_duplicates(duplicates: dict[str, list[dict]], apply: bool) -> str:
    """
    For each duplicate group, deletes all assets except the newest version.

    Parameters:
        apply  – False → only prints what would be deleted (dry-run, default)
                 True  → really sends DELETE to the GitHub API
                         (requires --delete flag and TOKEN with delete permission)

    Returns a one-line status string (used for the step summary).
    """
    if apply and not TOKEN:
        print("❌  To delete assets, set the GITHUB_TOKEN environment variable.")
        return "No token provided – nothing was deleted."

    print(f"\n{'[DRY-RUN] ' if not apply else ''}Deleting old duplicates...\n")

    delete_headers = {**headers, "Accept": "application/vnd.github+json"}
    deleted = 0
    skipped = 0

    for base, assets in duplicates.items():
        newest = newest_asset(assets)
        old_assets = [a for a in assets if a is not newest]

        for asset in old_assets:
            asset_id    = asset["id"]
            release_tag = asset["release_tag"]
            asset_name  = asset["name"]

            delete_url = f"{API_ROOT}/releases/assets/{asset_id}"

            if not apply:
                print(f"  🗑️  [dry-run] DELETE {asset_name}  (id={asset_id}, release={release_tag})")
                continue

            try:
                resp = requests.delete(delete_url, headers=delete_headers, timeout=TIMEOUT)
            except requests.RequestException as e:
                print(f"  ❌  Network error while deleting {asset_name} – {e}")
                skipped += 1
                continue

            if resp.status_code == 204:
                print(f"  ✅  Deleted: {asset_name}  (id={asset_id}, release={release_tag})")
                deleted += 1
            else:
                print(f"  ❌  Error {resp.status_code} while deleting: {asset_name} – {resp.text[:200]}")
                skipped += 1

    if not apply:
        old_count = sum(len(v) - 1 for v in duplicates.values())
        print(f"\n[DRY-RUN] {old_count} old assets would be deleted. "
              f"Run with --delete to actually delete them.")
        return f"[dry-run] {old_count} old assets would be deleted."

    print(f"\nDone: deleted {deleted}, skipped {skipped}.")
    return f"Deleted {deleted}, skipped {skipped}."

# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Find duplicate release assets (same package in multiple versions) "
                    "and optionally delete all but the newest version."
    )
    parser.add_argument("--delete", action="store_true",
                        help="actually delete old duplicate assets (default: dry-run report only)")
    args = parser.parse_args()

    releases   = fetch_releases()
    all_assets = collect_assets(releases)
    duplicates = group_duplicates(all_assets)

    if not duplicates:
        print("No duplicates (packages in multiple versions).")
        return

    summary       = print_report(duplicates, all_assets)
    delete_status = delete_old_duplicates(duplicates, apply=args.delete)

    # In GitHub Actions: append the result to the job step summary
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write("### Duplicate release assets\n\n")
            fh.write(f"- {summary}\n")
            fh.write(f"- {delete_status}\n")

if __name__ == "__main__":
    main()