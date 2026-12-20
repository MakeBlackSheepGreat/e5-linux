#!/usr/bin/env python3
"""Verify NX302J offline-root files against upstream e12e6b0."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
from typing import Mapping, Sequence


UPSTREAM_COMMIT = "e12e6b0e0547cc3f54ddcdc0989f7214f15a9501"
PLUGIN_ROOT = "openwrt/luci-app-t551m/root/"


def _contract() -> tuple[tuple[str, str], ...]:
    explicit = (
        (
            "openwrt/overlay/www/luci-static/resources/view/modemmanager/status.js",
            "www/luci-static/resources/view/modemmanager/status.js",
        ),
        (
            "openwrt/luci-app-t551m/htdocs/luci-static/resources/view/mu300/sounds.js",
            "www/luci-static/resources/view/mu300/sounds.js",
        ),
        (
            "openwrt/overlay/usr/lib/e5/e5_sounds.py",
            "usr/lib/e5/e5_sounds.py",
        ),
        (
            "openwrt/overlay/usr/libexec/e5-notification-sound",
            "usr/libexec/e5-notification-sound",
        ),
        (
            "openwrt/overlay/usr/share/e5/ding.wav",
            "usr/share/e5/ding.wav",
        ),
        (
            "openwrt/overlay/usr/share/e5/call.wav",
            "usr/share/e5/call.wav",
        ),
        (
            "openwrt/overlay/usr/share/e5/beep.wav",
            "usr/share/e5/beep.wav",
        ),
        (
            "openwrt/luci-app-t551m/root/usr/libexec/rpcd/e5-sounds",
            "usr/libexec/rpcd/e5-sounds",
        ),
    )
    plugin_files = (
        "usr/libexec/e5-wifi-ciphers",
        "usr/share/rpcd/acl.d/e5-wifi-ciphers.json",
        "usr/share/rpcd/acl.d/e5-sounds.json",
        "usr/share/luci/menu.d/e5-sounds.json",
        "usr/libexec/unisoc-modem/euicc",
        "usr/libexec/rpcd/unisoc-network-performance",
        "usr/libexec/rpcd/unisoc-euicc",
        "usr/libexec/rpcd/mu300dash",
        "usr/libexec/unisoc-modem/battery-history",
        "usr/share/ucode/mu300/battery-history.uc",
        "etc/init.d/unisoc-battery-history",
    )
    return explicit + tuple((PLUGIN_ROOT + path, path) for path in plugin_files)


CONTRACT = _contract()


class UpstreamReadError(RuntimeError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git_blob(source_repo: Path, commit: str, source: str) -> bytes:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    process = subprocess.run(
        ["git", "-C", os.fspath(source_repo), "show", f"{commit}:{source}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=env,
    )
    if process.returncode:
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise UpstreamReadError(f"{source}: {detail or 'git show failed'}")
    return process.stdout


def load_upstream_files(
    source_repo: Path, commit: str = UPSTREAM_COMMIT
) -> dict[str, bytes]:
    try:
        return {
            source: _git_blob(source_repo, commit, source)
            for source, _target in CONTRACT
        }
    except OSError as exc:
        raise UpstreamReadError(str(exc)) from exc


def _target_state(root: Path, target: str) -> tuple[str, bytes | None]:
    current = root
    parts = PurePosixPath(target).parts
    for part in parts[:-1]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            return "missing", None
        except OSError:
            return "error", None
        if not stat.S_ISDIR(mode):
            return "not_regular", None

    current = current / parts[-1]
    try:
        mode = current.lstat().st_mode
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "error", None
    if not stat.S_ISREG(mode):
        return "not_regular", None
    try:
        return "present", current.read_bytes()
    except OSError:
        return "error", None


def check_root(root: Path, upstream: Mapping[str, bytes]) -> dict[str, object]:
    records: list[dict[str, object]] = []
    summary = {
        "checked": len(CONTRACT),
        "matched": 0,
        "mismatch": 0,
        "missing": 0,
        "not_regular": 0,
        "error": 0,
    }
    for source, target in CONTRACT:
        expected = upstream[source]
        state, actual = _target_state(root, target)
        if state == "present":
            status = "match" if actual == expected else "mismatch"
        else:
            status = state
        summary_key = "matched" if status == "match" else status
        summary[summary_key] += 1
        records.append(
            {
                "actual_sha256": None if actual is None else _sha256(actual),
                "expected_sha256": _sha256(expected),
                "source": source,
                "status": status,
                "target": target,
            }
        )
    return {"files": records, "ok": summary["matched"] == len(CONTRACT), "summary": summary}


def _report(
    root: Path, source_repo: Path, body: dict[str, object]
) -> dict[str, object]:
    return {
        "commit": UPSTREAM_COMMIT,
        "root": os.fspath(root),
        "source_repo": os.fspath(source_repo),
        **body,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--source-repo", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        upstream = load_upstream_files(args.source_repo)
        report = _report(
            args.root, args.source_repo, check_root(args.root, upstream)
        )
    except (UpstreamReadError, KeyError) as exc:
        report = _report(
            args.root,
            args.source_repo,
            {
                "error": str(exc),
                "files": [],
                "ok": False,
                "summary": {
                    "checked": 0,
                    "matched": 0,
                    "mismatch": 0,
                    "missing": 0,
                    "not_regular": 0,
                    "error": 1,
                },
            },
        )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
