#!/usr/bin/env python3
"""Sync a GitHub Release and its installer assets to Gitee Releases locally.

GitHub Actions overseas runners are severely throttled when uploading large
files to Gitee (~13 KB/s). Running this script from a domestic machine syncs
all release packages in ~20 seconds while skipping unchanged attachments.

Usage:
    $env:GITEE_TOKEN = "<your-gitee-pat>"
    uv run python -X utf8 tools/sync_gitee_release.py v0.1.0
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_OWNER = "liushuishengcai"
DEFAULT_REPO = "guhai-atlas-os"
USER_AGENT = "guhai-atlas-os-gitee-sync"


def _curl_bin() -> str:
    if os.name == "nt":
        found = shutil.which("curl.exe")
        if found:
            return found
    found = shutil.which("curl")
    if not found:
        raise SystemExit("Error: curl is required but was not found in PATH.")
    return found


def _api_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
    timeout: int = 60,
) -> tuple[int, object]:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", "replace")
        return exc.code, err


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _verify_local_file(path: Path, expected_size: int, expected_digest: str) -> bool:
    if not path.is_file() or path.stat().st_size != expected_size:
        return False
    if expected_digest.startswith("sha256:"):
        want = expected_digest.split(":", 1)[1].strip().lower()
        return _sha256_file(path) == want
    return True


def _download_asset(curl: str, url: str, dest: Path, expected_size: int, expected_digest: str) -> None:
    print(f"Downloading {dest.name} ({expected_size / (1024 * 1024):.2f} MB)...", flush=True)
    proc = subprocess.run(
        [
            curl,
            "-sSL",
            "--fail",
            "--retry", "3",
            "--connect-timeout", "30",
            "-o", str(dest),
            url,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise SystemExit(f"Failed to download {dest.name}: rc={proc.returncode} {proc.stderr.strip()}")
    if not _verify_local_file(dest, expected_size, expected_digest):
        raise SystemExit(f"Integrity check failed for downloaded {dest.name}")


def _upload_asset(curl: str, upload_url: str, token: str, asset_path: Path) -> None:
    size_mb = asset_path.stat().st_size / (1024 * 1024)
    last_err = ""
    for attempt in range(1, 4):
        print(f"Uploading {asset_path.name} ({size_mb:.2f} MB) [attempt {attempt}/3]...", flush=True)
        proc = subprocess.run(
            [
                curl,
                "-sS",
                "--http1.1",
                "-H", "Expect:",
                "--connect-timeout", "30",
                "--speed-time", "60",
                "--speed-limit", "1024",
                "--max-time", "600",
                "-w", "\nCURL_META:%{http_code}|%{time_total}|%{speed_upload}",
                "-X", "POST",
                upload_url,
                "-F", f"access_token={token}",
                "-F", f"file=@{asset_path}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        body_part, _, meta_part = proc.stdout.strip().rpartition("CURL_META:")
        code, elapsed, speed = (meta_part.split("|") + ["", "", ""])[:3]
        try:
            speed_kbs = float(speed) / 1024.0
        except ValueError:
            speed_kbs = 0.0
        if proc.returncode == 0 and code.startswith("2"):
            print(f"Uploaded {asset_path.name}: HTTP {code} in {elapsed}s ({speed_kbs:.1f} KB/s)", flush=True)
            return
        last_err = (
            f"attempt {attempt} failed: rc={proc.returncode} http={code} "
            f"time={elapsed}s speed={speed_kbs:.1f}KB/s stderr={proc.stderr.strip()} body={body_part.strip()[:300]}"
        )
        print(last_err, flush=True)
        if attempt < 3:
            time.sleep(3 * attempt)
    raise SystemExit(f"Upload failed for {asset_path.name}: {last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync a GitHub Release and its assets to Gitee Releases.")
    parser.add_argument("tag", help="Release tag to sync (e.g. v0.1.0)")
    parser.add_argument("--owner", default=DEFAULT_OWNER, help=f"GitHub owner (default: {DEFAULT_OWNER})")
    parser.add_argument("--repo", default=DEFAULT_REPO, help=f"GitHub repo (default: {DEFAULT_REPO})")
    parser.add_argument("--gitee-owner", default="", help="Gitee owner (defaults to --owner)")
    parser.add_argument("--gitee-repo", default="", help="Gitee repo (defaults to --repo)")
    parser.add_argument("--cache-dir", default="", help="Optional local folder to check for pre-downloaded zips")
    parser.add_argument("--force", action="store_true", help="Re-upload even if Gitee already has same name & size")
    parser.add_argument("--skip-assets", action="store_true", help="Only create/update Gitee Release title and notes")
    args = parser.parse_args()

    gitee_owner = args.gitee_owner or args.owner
    gitee_repo = args.gitee_repo or args.repo
    tag = args.tag.strip()

    token = os.environ.get("GITEE_TOKEN", "").strip()
    if not token:
        if sys.stdin.isatty():
            token = getpass.getpass("Gitee Personal Access Token (projects scope): ").strip()
        if not token:
            raise SystemExit("Error: GITEE_TOKEN environment variable is required.")

    curl = _curl_bin()

    # 1. Fetch GitHub Release metadata
    tag_q = urllib.parse.quote(tag, safe="")
    gh_url = f"https://api.github.com/repos/{args.owner}/{args.repo}/releases/tags/{tag_q}"
    gh_headers = {}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token:
        gh_headers["Authorization"] = f"Bearer {gh_token.strip()}"
    status, gh_rel = _api_json("GET", gh_url, headers=gh_headers)
    if status != 200 or not isinstance(gh_rel, dict):
        raise SystemExit(f"Failed to fetch GitHub release {tag}: HTTP {status} {gh_rel}")

    rel_name = (gh_rel.get("name") or f"Guhai Atlas OS {tag}").strip()
    rel_body = (gh_rel.get("body") or f"Guhai Atlas OS {tag}").strip()
    prerelease = bool(gh_rel.get("prerelease", False))
    target = (gh_rel.get("target_commitish") or "main").strip()
    gh_assets = gh_rel.get("assets") or []
    print(f"GitHub Release {tag}: {rel_name} ({len(gh_assets)} assets)", flush=True)

    # 2. Create or update Gitee Release
    gitee_base = f"https://gitee.com/api/v5/repos/{gitee_owner}/{gitee_repo}"
    gitee_headers = {"Authorization": f"token {token}"}
    status, existing = _api_json("GET", f"{gitee_base}/releases/tags/{tag_q}", headers=gitee_headers)
    if status == 200 and isinstance(existing, dict) and existing.get("id"):
        release_id = existing["id"]
        status, updated = _api_json(
            "PATCH",
            f"{gitee_base}/releases/{release_id}",
            headers=gitee_headers,
            payload={
                "access_token": token,
                "tag_name": tag,
                "name": rel_name,
                "body": rel_body,
                "prerelease": prerelease,
            },
        )
        if status not in (200, 201):
            raise SystemExit(f"Failed to update Gitee release {release_id}: HTTP {status} {updated}")
        print(f"Updated Gitee release id={release_id} tag={tag}", flush=True)
    elif status in (200, 404):
        status, created = _api_json(
            "POST",
            f"{gitee_base}/releases",
            headers=gitee_headers,
            payload={
                "access_token": token,
                "tag_name": tag,
                "name": rel_name,
                "body": rel_body,
                "prerelease": prerelease,
                "target_commitish": target,
            },
        )
        if status not in (200, 201) or not isinstance(created, dict) or not created.get("id"):
            raise SystemExit(f"Failed to create Gitee release for {tag}: HTTP {status} {created}")
        release_id = created["id"]
        print(f"Created Gitee release id={release_id} tag={tag}", flush=True)
    else:
        raise SystemExit(f"Failed to query Gitee release for {tag}: HTTP {status} {existing}")

    if args.skip_assets:
        return

    # 3. Sync attachments (skip unchanged same-size files unless --force)
    status, existing_files = _api_json("GET", f"{gitee_base}/releases/{release_id}/attach_files", headers=gitee_headers)
    if status != 200 or not isinstance(existing_files, list):
        raise SystemExit(f"Failed to list Gitee release attachments: HTTP {status} {existing_files}")
    by_name: dict[str, list[dict]] = {}
    for item in existing_files:
        by_name.setdefault(item.get("name", ""), []).append(item)

    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else None
    upload_url = f"{gitee_base}/releases/{release_id}/attach_files"

    with tempfile.TemporaryDirectory(prefix="gitee-sync-") as tmp_str:
        tmp_dir = Path(tmp_str)
        for asset in gh_assets:
            name = asset["name"]
            size = int(asset["size"])
            digest = str(asset.get("digest") or "")
            download_url = asset["browser_download_url"]

            matches = by_name.get(name, [])
            if not args.force and len(matches) == 1 and int(matches[0].get("size") or -1) == size:
                print(f"Skipping unchanged attachment {name} ({size} bytes)", flush=True)
                continue

            stage_path = tmp_dir / name
            reused = False
            if cache_dir:
                candidate = cache_dir / name
                if _verify_local_file(candidate, size, digest):
                    shutil.copy2(candidate, stage_path)
                    print(f"Reused verified local file {candidate}", flush=True)
                    reused = True
            if not reused:
                _download_asset(curl, download_url, stage_path, size, digest)

            for old in matches:
                old_id = old.get("id")
                if old_id:
                    del_status, del_body = _api_json(
                        "DELETE",
                        f"{gitee_base}/releases/{release_id}/attach_files/{old_id}",
                        headers=gitee_headers,
                    )
                    if del_status not in (200, 204):
                        raise SystemExit(f"Failed to delete old attachment {name} ({old_id}): HTTP {del_status} {del_body}")
                    print(f"Removed old Gitee attachment {name} (id={old_id})", flush=True)

            _upload_asset(curl, upload_url, token, stage_path)

    # 4. Final verification
    status, final_files = _api_json("GET", f"{gitee_base}/releases/{release_id}/attach_files", headers=gitee_headers)
    if status != 200 or not isinstance(final_files, list):
        raise SystemExit(f"Failed to verify Gitee release attachments: HTTP {status} {final_files}")
    print(f"\nGitee Release {tag} verified ({len(final_files)} attachments):", flush=True)
    for item in final_files:
        print(f"  - {item.get('name')} ({item.get('size')} bytes) -> {item.get('browser_download_url')}", flush=True)


if __name__ == "__main__":
    main()
