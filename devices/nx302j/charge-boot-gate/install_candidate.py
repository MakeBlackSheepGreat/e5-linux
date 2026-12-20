#!/usr/bin/env python3
"""Transactional installer and rollback tool for the NX302J charge boot gate.

The installer is intentionally limited to the candidate gate, native charge
controller/CLI files and the single e5-charge.main.nx_gate option. It never
touches boot slots, misc, devices, services, or reboot state.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
from typing import Any, Callable


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from candidate_lib import (  # noqa: E402
    CandidateError,
    PRESERVED_OPTIONS,
    PROFILE,
    UCI_OPTION,
    UCI_PACKAGE,
    UCI_SECTION,
    UCI_VALUE,
    entry_matches,
    mode_of,
    parse_uci_main,
    render_uci_activation,
    safe_relative,
    sha256_bytes,
    sha256_file,
    validate_baseline_options,
    verify_candidate,
)


def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    source_path = Path(source)
    target_path = Path(target)
    if source_path.is_symlink():
        # os.replace on Windows rejects symlink sources. Copy the link itself
        # into an offline test root, preserving its target.
        if os.name != "nt":
            os.replace(source, target)
            return
        try:
            target_path.unlink()
        except FileNotFoundError:
            pass
        os.symlink(os.readlink(source_path), target_path)
        source_path.unlink()
        return
    try:
        os.replace(source, target)
    except OSError:
        if os.name != "nt":
            raise
        data = source_path.read_bytes()
        target_path.write_bytes(data)
        try:
            source_path.unlink()
        except FileNotFoundError:
            pass


UCI_RELATIVE = "etc/config/e5-charge"
SUPPLY_ROOT = "sys/class/power_supply"
INPUT_ROOT = "sys/class/input"
BOOTARGS_CANDIDATES = (
    "sys/firmware/devicetree/base/chosen/bootargs",
    "proc/device-tree/chosen/bootargs",
)
REQUIRED_EXECUTABLES = (
    "usr/bin/python3",
    "usr/bin/ucode",
    "usr/bin/flock",
)
FaultHook = Callable[[str, str | None], None]


class InstallError(RuntimeError):
    """Installation failed; details may include a completed rollback report."""

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.details = details or {}


def fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.charge-gate-", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), mode)
            else:
                os.chmod(temporary, mode)
        _replace_file(temporary, path)
        fsync_directory(path.parent)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def atomic_symlink(path: Path, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.charge-gate-link-{os.getpid()}"
    if os.path.lexists(temporary):
        os.unlink(temporary)
    os.symlink(target, temporary)
    try:
        _replace_file(temporary, path)
        fsync_directory(path.parent)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def target_path(root: Path, relative: str) -> Path:
    parts = safe_relative(relative)
    current = root
    for part in parts.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise InstallError(f"symlink parent is refused: {current}")
        if current.exists() and not current.is_dir():
            raise InstallError(f"parent is not a directory: {current}")
    destination = root.joinpath(*parts.parts)
    if destination.exists() and destination.is_dir() and not destination.is_symlink():
        raise InstallError(f"target is a directory: {relative}")
    return destination


def _read_text(root: Path, relative: str) -> str | None:
    path = root.joinpath(*PurePosixPath(relative).parts)
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _bitmap_has_linux_word(text: str, bit: int) -> bool:
    words = text.split()[::-1]
    word_index, offset = divmod(bit, 64)
    if word_index >= len(words):
        return False
    try:
        return bool(int(words[word_index], 16) & (1 << offset))
    except ValueError:
        return False


def preflight(root: Path) -> dict[str, Any]:
    if not root.is_dir():
        raise InstallError(f"target root is unavailable: {root}")
    markers = []
    for relative in ("run/mu300/device", "etc/e5/device-profile"):
        value = _read_text(root, relative)
        if value is not None:
            markers.append((relative, value.strip()))
    if not markers or any(value != PROFILE for _, value in markers):
        raise InstallError(f"target is not {PROFILE}: {markers}")
    bootargs = None
    for relative in BOOTARGS_CANDIDATES:
        bootargs = _read_text(root, relative)
        if bootargs is not None:
            break
    if bootargs is None:
        raise InstallError("chosen/bootargs is unavailable")
    if re.search(
        r"(?:^|\s)(?:sprdboot|androidboot)\.mode=charger(?:\s|$)",
        bootargs.replace("\x00", " "),
    ):
        raise InstallError("refusing install during charger boot")
    for relative in REQUIRED_EXECUTABLES:
        path = root.joinpath(*PurePosixPath(relative).parts)
        if not path.is_file():
            raise InstallError(f"runtime dependency is missing: /{relative}")
    supply_root = root / "sys/class/power_supply"
    charger = supply_root / "bq256xx-charger"
    gauge = supply_root / "sc27xx-fgu"
    charger_type = (charger / "type").read_text(encoding="ascii").strip()
    gauge_type = (gauge / "type").read_text(encoding="ascii").strip()
    if charger_type != "USB":
        raise InstallError(f"unexpected charger type: {charger_type}")
    if gauge_type != "Battery":
        raise InstallError(f"unexpected fuel gauge type: {gauge_type}")
    if (
        (charger / "online").read_text(encoding="ascii").strip() not in ("0", "1")
        or not re.fullmatch(
            r"[0-9]{1,3}", (gauge / "capacity").read_text(encoding="ascii").strip()
        )
    ):
        raise InstallError("charger online or gauge capacity is unreadable")
    power_keys = []
    for event in sorted((root / "sys/class/input").glob("event*")):
        key_file = event / "device/capabilities/key"
        try:
            if _bitmap_has_linux_word(key_file.read_text(encoding="ascii"), 116):
                power_keys.append(event.name)
        except OSError:
            continue
    if not power_keys:
        raise InstallError("no KEY_POWER input device is present")
    uci_path = target_path(root, UCI_RELATIVE)
    if not uci_path.is_file() or uci_path.is_symlink():
        raise InstallError("e5-charge UCI file is unavailable")
    original_uci = uci_path.read_bytes()
    try:
        original_text = original_uci.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstallError("e5-charge UCI file is not UTF-8") from error
    options = parse_uci_main(original_text)
    validate_baseline_options(options)
    desired_text = render_uci_activation(original_text, UCI_VALUE)
    desired_uci = desired_text.encode("utf-8")
    return {
        "markers": markers,
        "boot_mode_charger": False,
        "power_keys": power_keys,
        "charger_online": (charger / "online").read_text(encoding="ascii").strip(),
        "gauge_capacity": (gauge / "capacity").read_text(encoding="ascii").strip(),
        "uci_path": uci_path,
        "uci_before": original_uci,
        "uci_after": desired_uci,
        "uci_mode": mode_of(uci_path),
        "uci_options_before": options,
    }


def _default_backup_dir(root: Path) -> Path:
    base = root / "etc/nx-cx-screen"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = base / f"charge-boot-gate-{stamp}"
    suffix = 2
    while os.path.lexists(candidate):
        candidate = base / f"charge-boot-gate-{stamp}-{suffix}"
        suffix += 1
    return candidate


def _backup_entry(root: Path, backup_dir: Path, relative: str) -> dict[str, Any]:
    path = target_path(root, relative)
    entry: dict[str, Any] = {"path": relative, "existed": os.path.lexists(path)}
    if not entry["existed"]:
        entry["type"] = "missing"
        return entry
    if path.is_symlink():
        entry["type"] = "symlink"
        entry["target"] = os.readlink(path)
        return entry
    if not path.is_file():
        raise InstallError(f"unsupported existing target type: {relative}")
    data = path.read_bytes()
    entry.update(
        {
            "type": "file",
            "mode": f"0{mode_of(path):o}"[-4:],
            "size": len(data),
            "sha256": sha256_bytes(data),
        }
    )
    destination = backup_dir / "files" / PurePosixPath(relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    if os.name != "nt":
        os.chmod(destination, mode_of(path))
    return entry


def _write_backup_manifest(backup_dir: Path, data: dict[str, Any]) -> None:
    atomic_write(
        backup_dir / "backup.json",
        (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(),
        0o600,
    )


def _restore_entry(
    root: Path,
    backup_dir: Path,
    entry: dict[str, Any],
    hook: FaultHook | None = None,
) -> None:
    relative = entry["path"]
    destination = target_path(root, relative)
    if not entry["existed"]:
        if os.path.lexists(destination):
            os.unlink(destination)
            fsync_directory(destination.parent)
    elif entry["type"] == "symlink":
        atomic_symlink(destination, entry["target"])
    elif entry["type"] == "file":
        source = backup_dir / "files" / PurePosixPath(relative)
        data = source.read_bytes()
        if sha256_bytes(data) != entry["sha256"]:
            raise InstallError(f"backup digest mismatch: {relative}")
        atomic_write(destination, data, int(entry["mode"], 8))
    else:
        raise InstallError(f"unknown backup type: {relative}")
    if hook:
        hook("after_rollback_write", relative)


def _entry_restored(root: Path, backup_dir: Path, entry: dict[str, Any]) -> bool:
    path = target_path(root, entry["path"])
    if not entry["existed"]:
        return not os.path.lexists(path)
    if entry["type"] == "symlink":
        return path.is_symlink() and os.readlink(path) == entry["target"]
    if path.is_symlink() or not path.is_file():
        return False
    data = path.read_bytes()
    source = backup_dir / "files" / PurePosixPath(entry["path"])
    if not source.is_file():
        return False
    if sha256_bytes(data) != entry["sha256"]:
        return False
    if os.name != "nt" and mode_of(path) != int(entry["mode"], 8):
        return False
    return data == source.read_bytes()


def rollback_from_backup(
    root: Path,
    backup_dir: Path,
    hook: FaultHook | None = None,
) -> dict[str, Any]:
    root = root.resolve()
    backup_dir = backup_dir.resolve()
    manifest = json.loads(
        (backup_dir / "backup.json").read_text(encoding="utf-8")
    )
    if manifest.get("profile") != PROFILE:
        raise InstallError("backup profile mismatch")
    entries = list(manifest.get("entries", {}).values())
    errors = []
    for entry in reversed(entries):
        try:
            _restore_entry(root, backup_dir, entry, hook)
        except BaseException as error:
            errors.append(f"{entry.get('path')}:{error}")
    mismatches = []
    for entry in entries:
        try:
            if not _entry_restored(root, backup_dir, entry):
                mismatches.append(entry["path"])
        except BaseException as error:
            mismatches.append(f"{entry['path']}:{error}")
    for relative in sorted(
        manifest.get("created_dirs", []),
        key=lambda item: len(PurePosixPath(item).parts),
        reverse=True,
    ):
        directory = root.joinpath(*safe_relative(relative).parts)
        if not os.path.lexists(directory):
            continue
        try:
            directory.rmdir()
            fsync_directory(directory.parent)
        except BaseException as error:
            errors.append(f"{relative}:{error}")
    ok = not errors and not mismatches
    result = {
        "attempted": True,
        "ok": ok,
        "errors": errors,
        "mismatches": mismatches,
        "backup": str(backup_dir),
    }
    if not ok:
        raise InstallError("rollback verification failed", {"rollback": result})
    return result


def _verify_transaction(
    root: Path,
    files: dict[str, dict[str, Any]],
    before_options: dict[str, str],
    created_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    problems = []
    readback = {}
    for relative, item in sorted(files.items()):
        path = target_path(root, relative)
        if not entry_matches(path, item):
            problems.append(relative)
        elif item["type"] == "file":
            readback[relative] = {
                "sha256": sha256_file(path),
                "mode": f"0{mode_of(path):o}"[-4:],
            }
        else:
            readback[relative] = {"target": os.readlink(path)}
    uci_path = target_path(root, UCI_RELATIVE)
    after_options = parse_uci_main(uci_path.read_text(encoding="utf-8"))
    if after_options.get(UCI_OPTION) != UCI_VALUE:
        problems.append(UCI_RELATIVE)
    preserved_before = {
        key: value for key, value in before_options.items() if key != UCI_OPTION
    }
    preserved_after = {
        key: value for key, value in after_options.items() if key != UCI_OPTION
    }
    if preserved_before != preserved_after:
        problems.append(UCI_RELATIVE + ":preserved-options")
    readback[UCI_RELATIVE] = {
        "sha256": sha256_file(uci_path),
        "nx_gate": after_options.get(UCI_OPTION),
        "preserved": list(PRESERVED_OPTIONS),
        "options": {key: after_options[key] for key in PRESERVED_OPTIONS if key in after_options},
    }
    if problems:
        raise InstallError(
            "post-write readback mismatch: " + ",".join(problems)
        )
    return readback


def install_candidate(
    candidate_dir: Path,
    root: Path,
    *,
    backup_dir: Path | None = None,
    dry_run: bool = False,
    hook: FaultHook | None = None,
) -> dict[str, Any]:
    root = root.resolve()
    candidate_dir = candidate_dir.resolve()
    try:
        manifest, files = verify_candidate(candidate_dir)
    except CandidateError as error:
        raise InstallError(str(error)) from error
    state = preflight(root)
    uci_path: Path = state["uci_path"]
    desired_uci: bytes = state["uci_after"]
    changed_files = []
    unchanged_files = []
    for relative, item in sorted(files.items()):
        path = target_path(root, relative)
        if entry_matches(path, item):
            unchanged_files.append(relative)
        else:
            if path.is_symlink() and item["type"] != "symlink":
                raise InstallError(f"unexpected symlink target: {relative}")
            changed_files.append(relative)
    uci_changed = uci_path.read_bytes() != desired_uci
    summary: dict[str, Any] = {
        "candidate": str(candidate_dir),
        "root": str(root),
        "dry_run": dry_run,
        "changed_files": changed_files,
        "unchanged_files": unchanged_files,
        "uci_changed": uci_changed,
        "preflight": {
            "power_keys": state["power_keys"],
            "charger_online": state["charger_online"],
            "gauge_capacity": state["gauge_capacity"],
            "boot_mode_charger": False,
        },
    }
    if dry_run or (not changed_files and not uci_changed):
        summary["changed"] = False
        return summary
    if backup_dir is None:
        backup_dir = _default_backup_dir(root)
    else:
        backup_dir = backup_dir.resolve()
    if os.path.lexists(backup_dir):
        raise InstallError(f"backup directory already exists: {backup_dir}")
    backup_dir.mkdir(parents=True, mode=0o700)
    entries: dict[str, dict[str, Any]] = {}
    for relative in changed_files:
        entries[relative] = _backup_entry(root, backup_dir, relative)
    if uci_changed:
        entries[UCI_RELATIVE] = _backup_entry(root, backup_dir, UCI_RELATIVE)
    backup_manifest = {
        "schema": "nx302j-charge-boot-gate-backup-v1",
        "profile": PROFILE,
        "manifest_sha256": sha256_file(candidate_dir / "manifest.json"),
        "entries": entries,
        "uci_options_before": state["uci_options_before"],
        "created_dirs": [],
    }
    created_dirs: list[Path] = []
    for relative in changed_files:
        if entries[relative]["existed"]:
            continue
        parent = target_path(root, relative).parent
        while parent != root and not parent.exists():
            if parent not in created_dirs:
                created_dirs.append(parent)
            parent = parent.parent
    backup_manifest["created_dirs"] = [
        directory.relative_to(root).as_posix() for directory in created_dirs
    ]
    _write_backup_manifest(backup_dir, backup_manifest)
    order = [
        "opt/nx-e5/nx-charge-mode.py",
        "etc/init.d/nx-charge-mode",
        "usr/libexec/e5-charge-core.uc",
        "opt/nx-e5/nx-charge.uc",
        "etc/rc.d/S08nx-charge-mode",
    ]
    apply_order = [item for item in order if item in changed_files]
    try:
        for relative in apply_order:
            item = files[relative]
            destination = target_path(root, relative)
            if item["type"] == "symlink":
                atomic_symlink(destination, item["target"])
            else:
                source = candidate_dir / "root" / PurePosixPath(relative)
                atomic_write(destination, source.read_bytes(), int(item["mode"], 8))
            if hook:
                hook("after_write", relative)
        if uci_changed:
            atomic_write(uci_path, desired_uci, int(state["uci_mode"]))
            if hook:
                hook("after_write", UCI_RELATIVE)
        if hook:
            hook("before_verify", None)
        readback = _verify_transaction(root, files, state["uci_options_before"])
        if hook:
            hook("after_verify", None)
    except BaseException as error:
        try:
            rollback = rollback_from_backup(root, backup_dir, hook)
        except BaseException as rollback_error:
            details = getattr(rollback_error, "details", {})
            raise InstallError(
                f"install failed ({error}); rollback failed ({rollback_error})",
                {"original_error": str(error), "rollback": details.get("rollback")},
            ) from error
        raise InstallError(
            f"install failed and rolled back: {error}",
            {
                "original_error": str(error),
                "rollback": rollback,
                "backup": str(backup_dir),
            },
        ) from error
    summary["changed"] = True
    summary["backup"] = str(backup_dir)
    summary["readback"] = readback
    summary["uci_before_sha256"] = sha256_bytes(state["uci_before"])
    summary["uci_after_sha256"] = sha256_bytes(desired_uci)
    summary["manifest_sha256"] = sha256_bytes(
        (candidate_dir / "manifest.json").read_bytes()
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate", type=Path, default=HERE / "candidate"
    )
    parser.add_argument("--root", type=Path, default=Path("/"))
    parser.add_argument("--backup-dir", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true")
    action.add_argument("--rollback", type=Path)
    args = parser.parse_args(argv)
    if args.rollback:
        result = rollback_from_backup(args.root, args.rollback)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    result = install_candidate(
        args.candidate,
        args.root,
        backup_dir=args.backup_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except InstallError as error:
        print("charge-boot-gate: " + str(error), file=sys.stderr)
        if error.details:
            print(
                json.dumps(error.details, ensure_ascii=False, sort_keys=True),
                file=sys.stderr,
            )
        raise SystemExit(2)

