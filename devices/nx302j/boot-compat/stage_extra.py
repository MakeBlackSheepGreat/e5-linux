#!/usr/bin/env python3
"""Stage the NX302J Android-return and 180-second health-gate increment.

This module deliberately stays separate from ``devices/nx302j/stage.py`` so
the independent boot-control change can be reviewed and merged without
touching build/install registration owned by other workstreams. Call
``stage(root)`` from the offline staging pipeline after the profile marker
has been written.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import tempfile


HERE = Path(__file__).resolve().parent
PROFILE = "nx302j"
FILE_MODE = 0o755
CONFIG_MODE = 0o644

RUNTIME_FILES: dict[str, tuple[Path, int]] = {
    "usr/libexec/nx-boot-compat/nx-trial-guard": (
        HERE / "root/usr/libexec/nx-boot-compat/nx-trial-guard",
        FILE_MODE,
    ),
    "etc/init.d/nx-trial-guard": (
        HERE / "root/etc/init.d/nx-trial-guard",
        FILE_MODE,
    ),
    "usr/libexec/nx-boot-compat/nx-handoff-sync": (
        HERE / "root/usr/libexec/nx-boot-compat/nx-handoff-sync",
        FILE_MODE,
    ),
    "etc/init.d/nx-handoff-sync": (
        HERE / "root/etc/init.d/nx-handoff-sync",
        FILE_MODE,
    ),
}

ANDROID_FILES: dict[str, tuple[Path, int]] = {
    "usr/share/nx302j/android-return/module.prop": (
        HERE / "android-return/module.prop",
        CONFIG_MODE,
    ),
    "usr/share/nx302j/android-return/customize.sh": (
        HERE / "android-return/customize.sh",
        FILE_MODE,
    ),
    "usr/share/nx302j/android-return/service.sh": (
        HERE / "android-return/service.sh",
        FILE_MODE,
    ),
    "usr/share/nx302j/android-return/nx-android-return.sh": (
        HERE / "android-return/nx-android-return.sh",
        FILE_MODE,
    ),
}

FILES = {**RUNTIME_FILES, **ANDROID_FILES}
LINKS: dict[str, str] = {
    "etc/rc.d/S20nx-trial-guard": "../init.d/nx-trial-guard",
    "etc/rc.d/S21nx-handoff-sync": "../init.d/nx-handoff-sync",
}


class StageError(ValueError):
    """The offline root or increment source failed a safety check."""


def _normalized(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _validate_root(root: Path) -> Path:
    root = Path(root).resolve()
    if not root.is_dir():
        raise StageError("offline root does not exist")
    marker = root / "etc/e5/device-profile"
    if marker.is_symlink() or not marker.is_file():
        raise StageError("NX302J device profile is missing")
    if marker.read_text(encoding="utf-8", errors="replace").strip() != PROFILE:
        raise StageError("offline root belongs to another board")
    return root


def _check_no_symlink_ancestors(root: Path, relative: str) -> Path:
    current = root
    parts = relative.split("/")
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise StageError(f"managed path contains a symlink: {relative}")
        if current.exists() and not current.is_dir():
            raise StageError(f"managed parent is not a directory: {relative}")
    destination = current / parts[-1]
    try:
        destination.parent.resolve().relative_to(root)
    except ValueError as exc:
        raise StageError(f"managed path escapes offline root: {relative}") from exc
    return destination


def _read_source(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise StageError("missing boot-return source: " + path.name)
    data = _normalized(path.read_bytes())
    if not data or b"\x00" in data:
        raise StageError("invalid boot-return source: " + path.name)
    return data


def _write_if_changed(destination: Path, data: bytes, mode: int) -> bool:
    if destination.exists() or destination.is_symlink():
        if destination.is_symlink() or not destination.is_file():
            raise StageError("managed destination is not a regular file: " + destination.name)
        if destination.read_bytes() == data:
            if os.name != "nt" and stat.S_IMODE(destination.stat().st_mode) != mode:
                destination.chmod(mode)
                return True
            return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix="." + destination.name + ".nx-boot-extra.",
        dir=str(destination.parent),
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            temporary.chmod(mode)
        except OSError:
            pass
        os.replace(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return True


def _ensure_link(root: Path, relative: str, target: str) -> bool:
    destination = _check_no_symlink_ancestors(root, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        actual = os.readlink(destination).replace("\\", "/")
        if actual != target:
            raise StageError(f"unexpected symlink target: {relative}")
        return False
    if destination.exists():
        raise StageError(f"managed link path is not a symlink: {relative}")
    try:
        os.symlink(target, destination)
    except OSError as exc:
        raise StageError(f"cannot create symlink {relative}: {exc}") from exc
    return True


def stage(root: Path) -> tuple[str, ...]:
    root = _validate_root(root)
    sources = {relative: (_read_source(source), mode) for relative, (source, mode) in FILES.items()}
    destinations = {
        relative: _check_no_symlink_ancestors(root, relative)
        for relative in FILES
    }
    for relative in LINKS:
        _check_no_symlink_ancestors(root, relative)
    changed: list[str] = []
    for relative, (data, mode) in sources.items():
        if _write_if_changed(destinations[relative], data, mode):
            changed.append(relative)
    for relative, target in LINKS.items():
        if _ensure_link(root, relative, target):
            changed.append(relative)
    return tuple(changed)


def check(root: Path) -> tuple[str, ...]:
    root = _validate_root(root)
    changed: list[str] = []
    for relative, (source, mode) in FILES.items():
        data = _read_source(source)
        destination = _check_no_symlink_ancestors(root, relative)
        if (
            destination.is_symlink()
            or not destination.is_file()
            or destination.read_bytes() != data
            or (
                os.name != "nt"
                and stat.S_IMODE(destination.stat().st_mode) != mode
            )
        ):
            changed.append(relative)
    for relative, target in LINKS.items():
        destination = _check_no_symlink_ancestors(root, relative)
        if not destination.is_symlink():
            changed.append(relative)
            continue
        actual = os.readlink(destination).replace("\\", "/")
        if actual != target:
            changed.append(relative)
    return tuple(changed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--root", type=Path, help="stage into an NX302J offline root")
    action.add_argument("--check", type=Path, help="check an NX302J offline root")
    args = parser.parse_args(argv)
    try:
        changed = stage(args.root) if args.root is not None else check(args.check)
    except (OSError, StageError) as exc:
        print(f"NX302J boot-return staging failed: {exc}")
        return 1
    print("changed: " + (", ".join(changed) if changed else "none"))
    return 0 if args.root is not None or not changed else 2


if __name__ == "__main__":
    raise SystemExit(main())
