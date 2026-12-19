#!/usr/bin/env python3
"""Transactional offline source repair for the NX302J SC2355 TX watchdog.

The tool accepts only a caller-selected offline driver source tree.  It does
not contact a device, load or unload a module, start a service, or use a
network API.  Every edit is anchored to an exact, unique source fragment.

Use ``check`` first.  ``apply`` needs a new state directory outside the source
tree so byte-for-byte backups and the rollback manifest cannot be compiled or
packaged with the driver.  ``rollback`` refuses to overwrite a patched file
that changed after application.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys

from nx_offline import (
    OfflineError,
    cli_main,
    file_mode,
    read_regular,
    replace_atomic,
    resolve_root,
    safe_path,
    sha256,
    write_exclusive,
)


SCHEMA = 1
MANIFEST_NAME = "manifest.json"
BACKUP_DIR = "backups"


@dataclass(frozen=True)
class Patch:
    name: str
    layouts: tuple[str, ...]
    old: bytes
    new: bytes
    description: str


AP_QUEUE_OLD = (
    b"\tif (ret)\n"
    b'\t\tnetdev_err(ndev, "%s failed to start AP!\\n", __func__);\n'
    b"\n"
    b"\tnetif_carrier_on(ndev);"
)

AP_QUEUE_NEW = (
    b"\tif (ret) {\n"
    b'\t\tnetdev_err(ndev, "%s failed to start AP!\\n", __func__);\n'
    b"\t} else {\n"
    b"\t\tnetif_carrier_on(ndev);\n"
    b"\t\t/* NX302J: AP open defers TX until firmware accepts START_AP. */\n"
    b"\t\tif (vif->wdev.iftype == NL80211_IFTYPE_AP)\n"
    b"\t\t\tnetif_wake_queue(ndev);\n"
    b"\t}"
)

COND_RESCHED_OLD = (
    b"\t\ttx_work_queue(tx_mgmt);\n"
    b"\t}\n"
)

COND_RESCHED_NEW = (
    b"\t\ttx_work_queue(tx_mgmt);\n"
    b"\t\t/* NX302J: let RX and IRQ work run during accumulated TX polling.\n"
    b"\t\t * wait_for_completion() need not sleep while wakeups are pending;\n"
    b"\t\t * PREEMPT_NONE can otherwise starve RX until the TX watchdog fires.\n"
    b"\t\t */\n"
    b"\t\tcond_resched();\n"
    b"\t}\n"
)

ARP_OLD = (
    b'\tif (ethhdr->h_proto == htons(ETH_P_ARP)) {\n'
    b'\t\twl_info("incoming ARP packet\\n");'
)

ARP_NEW = (
    b"\tif (ethhdr->h_proto == htons(ETH_P_ARP)) {\n"
    b"\t\t/* NX302J: AP ARP uses the flow-controlled data queue.\n"
    b"\t\t * CMD_TX_DATA has no business-packet backpressure.\n"
    b"\t\t */\n"
    b"\t\tif (vif->mode == SPRD_MODE_AP || vif->mode == SPRD_MODE_P2P_GO)\n"
    b"\t\t\treturn 1;\n"
    b'\t\twl_info("incoming ARP packet\\n");'
)

DNS_OLD = (
    b"\t/*as CP request, send data with CMD */\n"
    b"\tif (is_data2cmd) {\n"
)

DNS_NEW = (
    b"\t/*as CP request, send data with CMD */\n"
    b"\tif (is_data2cmd) {\n"
    b"\t\t/* NX302J: ordinary AP DNS uses the data queue.  Preserve DHCP,\n"
    b"\t\t * VoWiFi and RTSP command handling.\n"
    b"\t\t */\n"
    b"\t\tif ((vif->mode == SPRD_MODE_AP || vif->mode == SPRD_MODE_P2P_GO) &&\n"
    b"\t\t    is_dns && !is_ipv4_dhcp && !is_ipv6_dhcp &&\n"
    b"\t\t    !is_vowifi2cmd && !is_alive_rtsp)\n"
    b"\t\t\treturn 1;\n"
    b"\n"
)

COMPLETION_OLD = (
    b"\tif (!misc_work) {\n"
    b'\t\tpr_err("%s out of memory\\n", __func__);\n'
    b"\t\treturn -1;\n"
    b"\t}"
)

COMPLETION_NEW = (
    b"\tif (!misc_work) {\n"
    b"\t\t/* NX302J: reclaim completed SDIO buffers even when work allocation\n"
    b"\t\t * fails.  The bus no longer owns this list; returning an error drops\n"
    b"\t\t * its only completion and shrinks the pool until TX stalls.\n"
    b"\t\t */\n"
    b"\t\tsc2355_handle_pop_list(&pop_work);\n"
    b"\t\treturn 0;\n"
    b"\t}"
)

TX_LAYOUTS = (
    "drivers/unisoc_platform/sprd_wlan_combo/sc2355/tx.c",
    "sc2355/tx.c",
)
CFG_LAYOUTS = (
    "drivers/unisoc_platform/sprd_wlan_combo/common/cfg80211.c",
    "common/cfg80211.c",
)
SDIO_LAYOUTS = (
    "drivers/unisoc_platform/sprd_wlan_combo/sc2355/sdio.c",
    "sc2355/sdio.c",
)

PATCHES = (
    Patch(
        "ap-queue-after-start",
        CFG_LAYOUTS,
        AP_QUEUE_OLD,
        AP_QUEUE_NEW,
        "wake the AP netdev queue after firmware accepts START_AP",
    ),
    Patch(
        "tx-completion-cond-resched",
        TX_LAYOUTS,
        COND_RESCHED_OLD,
        COND_RESCHED_NEW,
        "yield after accumulated TX completion polling",
    ),
    Patch(
        "ap-arp-data-queue",
        TX_LAYOUTS,
        ARP_OLD,
        ARP_NEW,
        "keep AP ARP on the flow-controlled data queue",
    ),
    Patch(
        "ap-dns-data-queue",
        TX_LAYOUTS,
        DNS_OLD,
        DNS_NEW,
        "keep ordinary AP DNS on the data queue while preserving exceptions",
    ),
    Patch(
        "sdio-oom-completion-reclaim",
        SDIO_LAYOUTS,
        COMPLETION_OLD,
        COMPLETION_NEW,
        "reclaim a completed SDIO list when work allocation fails",
    ),
)


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("ascii")


def _locate(root: Path, layouts: tuple[str, ...]) -> str:
    present: list[str] = []
    for relative in layouts:
        try:
            path = safe_path(root, relative)
        except OfflineError:
            continue
        if os.path.lexists(path):
            present.append(relative)
    if len(present) != 1:
        raise OfflineError(
            "expected exactly one source layout from "
            + ", ".join(layouts)
            + "; found "
            + (", ".join(present) if present else "none")
        )
    return present[0]


def _classify(data: bytes, patch: Patch) -> str:
    old_count = data.count(patch.old)
    new_count = data.count(patch.new)
    if new_count == 1:
        if old_count == 0:
            return "patched"
        # DNS_NEW retains DNS_OLD as its prefix, so one old occurrence inside
        # the new fragment is expected after patching.  A second occurrence
        # means the source is ambiguous and stays rejected below.
        if old_count == 1 and patch.new.count(patch.old) == 1:
            return "patched"
    if old_count == 1 and new_count == 0:
        return "pending"
    raise OfflineError(
        f"source anchor is not unique or is partially changed: {patch.name} "
        f"(old={old_count}, new={new_count})"
    )


def _inspect_sources(root: Path) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    grouped: dict[str, list[Patch]] = {}
    for patch in PATCHES:
        relative = _locate(root, patch.layouts)
        grouped.setdefault(relative, []).append(patch)
    source_states: list[dict[str, object]] = []
    patch_states: list[dict[str, object]] = []
    for relative, patches in grouped.items():
        path = safe_path(root, relative)
        data = read_regular(path)
        work = data
        for patch in patches:
            state = _classify(work, patch)
            patch_states.append(
                {"name": patch.name, "path": relative, "state": state}
            )
            if state == "pending":
                work = work.replace(patch.old, patch.new, 1)
        source_states.append(
            {
                "path": relative,
                "original": data,
                "expected": work,
                "mode": file_mode(path),
                "patch_names": [patch.name for patch in patches],
            }
        )
    return source_states, patch_states


def _require_state_outside(root: Path, state: Path) -> Path:
    supplied = Path(state)
    if os.path.lexists(supplied):
        try:
            info = supplied.lstat()
        except OSError as error:
            raise OfflineError(f"cannot inspect state path: {supplied}") from error
        if supplied.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(supplied):
            raise OfflineError(f"state path must not be a link: {supplied}")
        if info.st_ino:
            resolved = supplied.resolve(strict=True)
            try:
                resolved.relative_to(root)
            except ValueError:
                pass
            else:
                raise OfflineError("state directory must be outside source tree")
    else:
        resolved = supplied.parent.resolve(strict=False) / supplied.name
        try:
            resolved.relative_to(root)
        except ValueError:
            pass
        else:
            raise OfflineError("state directory must be outside source tree")
    if resolved.parent == resolved:
        raise OfflineError("filesystem root cannot be used as state directory")
    return resolved


def _new_state_directory(state: Path) -> None:
    if os.path.lexists(state):
        raise OfflineError(f"state directory must be new and empty: {state}")
    if not state.parent.is_dir():
        raise OfflineError(f"state parent directory is missing: {state.parent}")
    state.mkdir(mode=0o700)
    (state / BACKUP_DIR).mkdir(mode=0o700)


def _backup_name(index: int, relative: str) -> str:
    safe = relative.replace("/", "__")
    return f"{BACKUP_DIR}/{index:02d}-{safe}.bak"


def _load_manifest(state: Path) -> dict[str, object]:
    manifest_path = state / MANIFEST_NAME
    try:
        raw = read_regular(manifest_path)
        manifest = json.loads(raw.decode("ascii"))
    except (OfflineError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OfflineError(f"invalid rollback manifest: {manifest_path}") from error
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise OfflineError("unsupported rollback manifest schema")
    if manifest.get("tool") != "nx302j-wifi-timeout-source":
        raise OfflineError("rollback manifest belongs to another tool")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise OfflineError("rollback manifest has no files")
    return manifest


def apply(root: Path | str, state: Path | str) -> str:
    source_root = resolve_root(root)
    state_dir = _require_state_outside(source_root, Path(state))

    if state_dir.exists():
        manifest = _load_manifest(state_dir)
        files = manifest["files"]
        for entry in files:
            relative = entry["path"]
            path = safe_path(source_root, relative)
            current = read_regular(path)
            if sha256(current) != entry["patched_sha256"]:
                raise OfflineError(
                    f"applied source has drifted; refusing re-apply: {relative}"
                )
        return "already-applied"

    sources, patch_states = _inspect_sources(source_root)
    states = {item["state"] for item in patch_states}
    if states == {"patched"}:
        return "already-applied-without-manifest"
    if states != {"pending"}:
        raise OfflineError("source is partially patched; inspect before changing it")

    _new_state_directory(state_dir)
    manifest: dict[str, object] = {
        "schema": SCHEMA,
        "tool": "nx302j-wifi-timeout-source",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "patches": [patch.name for patch in PATCHES],
        "files": [],
        "phase": "applying",
    }
    replaced: list[dict[str, object]] = []
    try:
        for index, source in enumerate(sources):
            relative = str(source["path"])
            original = bytes(source["original"])
            expected = bytes(source["expected"])
            backup_relative = _backup_name(index, relative)
            backup_path = safe_path(state_dir, BACKUP_DIR) / Path(backup_relative).name
            write_exclusive(backup_path, original, 0o600)
            if read_regular(backup_path) != original:
                raise OfflineError(f"backup readback failed: {relative}")
            manifest["files"].append(
                {
                    "path": relative,
                    "original_sha256": sha256(original),
                    "patched_sha256": sha256(expected),
                    "backup": backup_relative,
                    "mode": int(source["mode"]),
                }
            )
        manifest_path = state_dir / MANIFEST_NAME
        write_exclusive(manifest_path, _json_bytes(manifest), 0o600)

        for source, entry in zip(sources, manifest["files"]):
            path = safe_path(source_root, str(source["path"]))
            current = read_regular(path)
            if sha256(current) != entry["original_sha256"]:
                raise OfflineError(
                    f"source changed before atomic replacement: {source['path']}"
                )
            replace_atomic(path, bytes(source["expected"]), int(source["mode"]))
            replaced.append(source)
            if sha256(read_regular(path)) != entry["patched_sha256"]:
                raise OfflineError(f"patched file readback failed: {source['path']}")

        manifest["phase"] = "applied"
        replace_atomic(manifest_path, _json_bytes(manifest), 0o600)
        return "applied"
    except Exception:
        restore_ok = True
        for source in reversed(replaced):
            try:
                replace_atomic(
                    safe_path(source_root, str(source["path"])),
                    bytes(source["original"]),
                    int(source["mode"]),
                )
            except Exception:
                restore_ok = False
        if restore_ok:
            shutil.rmtree(state_dir)
        else:
            manifest["phase"] = "rollback-failed"
            try:
                replace_atomic(state_dir / MANIFEST_NAME, _json_bytes(manifest), 0o600)
            except Exception:
                pass
        raise


def check(root: Path | str, state: Path | str | None = None) -> dict[str, object]:
    source_root = resolve_root(root)
    sources, patch_states = _inspect_sources(source_root)
    current_states = {item["state"] for item in patch_states}
    if current_states == {"pending"}:
        status = "patchable"
    elif current_states == {"patched"}:
        status = "patched"
    else:
        status = "partial"
    report: dict[str, object] = {
        "status": status,
        "root": str(source_root),
        "patches": patch_states,
        "files": [
            {
                "path": source["path"],
                "original_sha256": sha256(bytes(source["original"])),
                "expected_sha256": sha256(bytes(source["expected"])),
            }
            for source in sources
        ],
        "device_access": False,
        "network_access": False,
    }
    if state is not None and os.path.lexists(state):
        state_dir = _require_state_outside(source_root, Path(state))
        if state_dir.exists():
            manifest = _load_manifest(state_dir)
            rollback_ready = True
            for entry in manifest["files"]:
                current = read_regular(safe_path(source_root, entry["path"]))
                if sha256(current) not in (
                    entry["original_sha256"],
                    entry["patched_sha256"],
                ):
                    rollback_ready = False
            report["manifest_phase"] = manifest.get("phase")
            report["rollback_ready"] = rollback_ready
    return report


def rollback(root: Path | str, state: Path | str) -> str:
    source_root = resolve_root(root)
    state_dir = _require_state_outside(source_root, Path(state))
    if not state_dir.is_dir():
        raise OfflineError(f"missing state directory: {state_dir}")
    manifest = _load_manifest(state_dir)
    if manifest.get("phase") not in ("applying", "applied", "rollback-failed"):
        raise OfflineError(f"unsupported manifest phase: {manifest.get('phase')}")

    plan: list[tuple[Path, bytes, int, str]] = []
    for entry in manifest["files"]:
        relative = entry["path"]
        path = safe_path(source_root, relative)
        current = read_regular(path)
        current_hash = sha256(current)
        original = read_regular(safe_path(state_dir, entry["backup"]))
        if sha256(original) != entry["original_sha256"]:
            raise OfflineError(f"backup hash mismatch: {relative}")
        if current_hash == entry["patched_sha256"]:
            plan.append((path, original, int(entry["mode"]), relative))
        elif current_hash == entry["original_sha256"]:
            continue
        else:
            raise OfflineError(
                f"post-apply edit detected; refusing to overwrite {relative}"
            )

    for path, original, mode, _relative in plan:
        replace_atomic(path, original, mode)
        if read_regular(path) != original:
            raise OfflineError(f"rollback readback failed: {path}")
    shutil.rmtree(state_dir)
    return "rolled-back"


def _print_report(report: dict[str, object]) -> None:
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "apply", "rollback"):
        command = subparsers.add_parser(name)
        command.add_argument("source_tree", type=Path)
        if name != "check":
            command.add_argument("--state", type=Path, required=True)
        else:
            command.add_argument("--state", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "check":
        report = check(arguments.source_tree, arguments.state)
        _print_report(report)
        return 0 if report["status"] in ("patchable", "patched") else 1
    if arguments.command == "apply":
        try:
            outcome = apply(arguments.source_tree, arguments.state)
        except OfflineError:
            raise
        except Exception as error:
            raise OfflineError(f"application failed and was recovered: {error}") from error
        print(json.dumps({"status": outcome}, ensure_ascii=False))
        return 0
    outcome = rollback(arguments.source_tree, arguments.state)
    print(json.dumps({"status": outcome}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main(main))
