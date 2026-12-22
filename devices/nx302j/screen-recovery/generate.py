#!/usr/bin/env python3
"""Stage the bounded NX302J screen recovery component into an offline root.

The generator writes two firmware-owned executable files and the single
graphics autostart symlink:

* ``usr/libexec/nx302j/screen-recovery``
* ``etc/init.d/nx-screen-recovery``
* ``etc/rc.d/S95e5-infoscreen -> ../init.d/e5-infoscreen``
* ``etc/rc.d/S99nx-screen-recovery -> ../init.d/nx-screen-recovery``

It validates the NX302J board profile, rejects symlink targets, writes regular
files atomically, refuses competing graphics ``S*`` links, never touches user
configuration, and never runs on a device.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import tempfile


HERE = Path(__file__).resolve().parent
PROFILE = "nx302j"
RUNTIME_SOURCE = HERE / "screen_recovery.py"
INIT_SOURCE = HERE / "nx-screen-recovery.init"
RUNTIME_MARKER = "NX302J_SCREEN_RECOVERY_RUNTIME_V1"
INIT_MARKER = "NX302J_SCREEN_RECOVERY_INIT_V1"
RUNTIME_TARGET = Path("usr/libexec/nx302j/screen-recovery")
INIT_TARGET = Path("etc/init.d/nx-screen-recovery")
AUTOSTART_LINK = Path("etc/rc.d/S99nx-screen-recovery")
AUTOSTART_TARGET = "../init.d/nx-screen-recovery"
UPSTREAM_AUTOSTART_LINK = Path("etc/rc.d/S95e5-infoscreen")
UPSTREAM_AUTOSTART_TARGET = "../init.d/e5-infoscreen"
COMPETING_GRAPHICS_AUTOSTART = frozenset(
    ("nx-e5", "nx-session", "nx-display")
)
AUTOSTART_NAME = re.compile(r"^S([0-9]+)(.+)$", re.ASCII)
MANAGED_FILES = (RUNTIME_TARGET, INIT_TARGET)
FILE_MODE = 0o755
TRACK_POSIX_MODES = os.name != "nt"


class GenerationError(ValueError):
    """The target root or source template is not a supported input."""


def _normalized_source(path: Path, marker: str, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise GenerationError(f"missing {label} template")
    raw = path.read_bytes()
    if not raw or b"\x00" in raw:
        raise GenerationError(f"{label} template is empty or contains NUL")
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as error:
        raise GenerationError(f"{label} template is not UTF-8") from error
    if marker not in text:
        raise GenerationError(f"{label} template marker mismatch")
    if not text.endswith("\n"):
        text += "\n"
    return text.encode("utf-8")


def generated_files() -> dict[Path, bytes]:
    return {
        RUNTIME_TARGET: _normalized_source(
            RUNTIME_SOURCE,
            RUNTIME_MARKER,
            "screen recovery runtime",
        ),
        INIT_TARGET: _normalized_source(
            INIT_SOURCE,
            INIT_MARKER,
            "screen recovery init",
        ),
    }


def _validate_root(root: Path) -> Path:
    root = Path(root).resolve()
    if not root.is_dir():
        raise GenerationError("offline root does not exist")
    return root


def _validate_profile(root: Path) -> Path:
    marker = root / "etc/e5/device-profile"
    if marker.is_symlink() or not marker.is_file():
        raise GenerationError("NX302J device profile is missing")
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as error:
        raise GenerationError("NX302J device profile is not UTF-8") from error
    if profile != PROFILE:
        raise GenerationError("screen recovery profile belongs to another board")
    return root


def _check_target(
    root: Path,
    relative: Path,
    *,
    allow_final_symlink: bool = False,
) -> Path:
    current = root
    last_index = len(relative.parts) - 1
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink() and not (
            allow_final_symlink and index == last_index
        ):
            raise GenerationError(f"managed path contains a symlink: {relative}")
    destination = root / relative
    if allow_final_symlink:
        return destination
    try:
        destination.resolve().relative_to(root.resolve())
    except ValueError as error:
        raise GenerationError(f"managed path escapes offline root: {relative}") from error
    return destination


def _normalized_symlink_target(raw: str) -> str:
    return raw.replace("\\", "/")


def _check_autostart_conflicts(root: Path) -> None:
    rc_dir = root / "etc/rc.d"
    for candidate in (root / "etc", rc_dir):
        if candidate.is_symlink():
            raise GenerationError("autostart directory contains a symlink")
    if not rc_dir.exists():
        return
    if not rc_dir.is_dir():
        raise GenerationError("etc/rc.d is not a directory")
    for entry in sorted(rc_dir.iterdir(), key=lambda item: item.name):
        match = AUTOSTART_NAME.fullmatch(entry.name)
        if match is None:
            continue
        service = match.group(2)
        if service == "e5-infoscreen" and entry.name != UPSTREAM_AUTOSTART_LINK.name:
            raise GenerationError(
                "conflicting graphics autostart link: etc/rc.d/" + entry.name
            )
        if service in COMPETING_GRAPHICS_AUTOSTART:
            raise GenerationError(
                "conflicting graphics autostart link: etc/rc.d/" + entry.name
            )
        if (
            service == "nx-screen-recovery"
            and entry.name != AUTOSTART_LINK.name
        ):
            raise GenerationError(
                "duplicate screen recovery autostart link: etc/rc.d/"
                + entry.name
            )


def _check_autostart_link(root: Path) -> bool:
    destination = _check_target(
        root, AUTOSTART_LINK, allow_final_symlink=True
    )
    if not os.path.lexists(destination):
        return False
    info = os.lstat(destination)
    if not stat.S_ISLNK(info.st_mode):
        raise GenerationError(
            "screen recovery autostart path is not a symlink"
        )
    target = _normalized_symlink_target(os.readlink(destination))
    if target != AUTOSTART_TARGET:
        raise GenerationError(
            "unexpected screen recovery autostart target: " + target
        )
    return True


def _check_upstream_autostart_link(root: Path) -> bool:
    destination = _check_target(
        root, UPSTREAM_AUTOSTART_LINK, allow_final_symlink=True
    )
    if not os.path.lexists(destination):
        return False
    info = os.lstat(destination)
    if not stat.S_ISLNK(info.st_mode):
        raise GenerationError(
            "upstream e5-infoscreen autostart path is not a symlink"
        )
    target = _normalized_symlink_target(os.readlink(destination))
    if target != UPSTREAM_AUTOSTART_TARGET:
        raise GenerationError(
            "unexpected upstream e5-infoscreen autostart target: " + target
        )
    return True


def _ensure_autostart_link(root: Path) -> bool:
    destination = _check_target(
        root, AUTOSTART_LINK, allow_final_symlink=True
    )
    if _check_autostart_link(root):
        return False
    current = root
    for part in AUTOSTART_LINK.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise GenerationError(
                "autostart path contains a symlink: " + str(AUTOSTART_LINK)
            )
        if current.exists():
            if not current.is_dir():
                raise GenerationError(
                    "autostart parent is not a directory: " + str(current)
                )
            continue
        current.mkdir()
    try:
        os.symlink(AUTOSTART_TARGET, destination)
    except OSError as error:
        raise GenerationError(
            f"cannot create screen recovery autostart link: {error}"
        ) from error
    return True


def _ensure_upstream_autostart_link(root: Path) -> bool:
    destination = _check_target(
        root, UPSTREAM_AUTOSTART_LINK, allow_final_symlink=True
    )
    if _check_upstream_autostart_link(root):
        return False
    current = root
    for part in UPSTREAM_AUTOSTART_LINK.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise GenerationError(
                "autostart path contains a symlink: "
                + str(UPSTREAM_AUTOSTART_LINK)
            )
        if current.exists():
            if not current.is_dir():
                raise GenerationError(
                    "autostart parent is not a directory: " + str(current)
                )
            continue
        current.mkdir()
    try:
        os.symlink(UPSTREAM_AUTOSTART_TARGET, destination)
    except OSError as error:
        raise GenerationError(
            f"cannot create upstream e5-infoscreen autostart link: {error}"
        ) from error
    return True


def _write_atomic(path: Path, data: bytes, mode: int = FILE_MODE) -> bool:
    if path.exists():
        if not path.is_file() or path.is_symlink():
            raise GenerationError(f"managed path is not a regular file: {path.name}")
        if path.read_bytes() == data:
            changed = False
            try:
                if (
                    TRACK_POSIX_MODES
                    and stat.S_IMODE(path.stat().st_mode) != mode
                ):
                    path.chmod(mode)
                    changed = True
            except OSError:
                pass
            return changed
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".nx-screen-recovery.tmp")
    try:
        temporary.write_bytes(data)
        try:
            temporary.chmod(mode)
        except OSError:
            pass
        try:
            os.replace(temporary, path)
        except OSError:
            if os.name != "nt":
                raise
            path.write_bytes(data)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return True


def stage(root: Path) -> tuple[str, ...]:
    root = _validate_profile(_validate_root(root))
    files = generated_files()
    _check_autostart_conflicts(root)
    _check_autostart_link(root)
    _check_upstream_autostart_link(root)
    destinations = {
        relative: _check_target(root, relative) for relative in MANAGED_FILES
    }
    changed = []
    for relative in MANAGED_FILES:
        if _write_atomic(destinations[relative], files[relative]):
            changed.append(relative.as_posix())
    if _ensure_upstream_autostart_link(root):
        changed.append(UPSTREAM_AUTOSTART_LINK.as_posix())
    if _ensure_autostart_link(root):
        changed.append(AUTOSTART_LINK.as_posix())
    return tuple(changed)


def check(root: Path) -> tuple[str, ...]:
    root = _validate_profile(_validate_root(root))
    files = generated_files()
    _check_autostart_conflicts(root)
    link_present = _check_autostart_link(root)
    upstream_present = _check_upstream_autostart_link(root)
    changed = []
    for relative in MANAGED_FILES:
        destination = _check_target(root, relative)
        if not destination.is_file() or destination.is_symlink():
            changed.append(relative.as_posix())
            continue
        mode_mismatch = (
            TRACK_POSIX_MODES
            and stat.S_IMODE(destination.stat().st_mode) != FILE_MODE
        )
        if destination.read_bytes() != files[relative] or mode_mismatch:
            changed.append(relative.as_posix())
    if not upstream_present:
        changed.append(UPSTREAM_AUTOSTART_LINK.as_posix())
    if not link_present:
        changed.append(AUTOSTART_LINK.as_posix())
    return tuple(changed)


def stage_empty(root: Path) -> tuple[str, ...]:
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    files = generated_files()
    _check_autostart_conflicts(root)
    _check_autostart_link(root)
    _check_upstream_autostart_link(root)
    changed = []
    for relative in MANAGED_FILES:
        destination = _check_target(root, relative)
        if _write_atomic(destination, files[relative]):
            changed.append(relative.as_posix())
    if _ensure_upstream_autostart_link(root):
        changed.append(UPSTREAM_AUTOSTART_LINK.as_posix())
    if _ensure_autostart_link(root):
        changed.append(AUTOSTART_LINK.as_posix())
    return tuple(changed)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--root",
        type=Path,
        help="existing NX302J offline root to update",
    )
    action.add_argument(
        "--stage-empty",
        type=Path,
        help="write a standalone generated payload tree",
    )
    action.add_argument(
        "--check",
        type=Path,
        help="check an existing NX302J offline root without writing",
    )
    args = parser.parse_args(argv)
    try:
        if args.stage_empty is not None:
            changed = stage_empty(args.stage_empty)
            print("changed: " + (", ".join(changed) if changed else "none"))
            return 0
        if args.check is not None:
            changed = check(args.check)
            print("changed: " + (", ".join(changed) if changed else "none"))
            return 2 if changed else 0
        changed = stage(args.root)
        print("changed: " + (", ".join(changed) if changed else "none"))
        return 0
    except (GenerationError, OSError) as error:
        print(f"screen recovery generation failed: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
