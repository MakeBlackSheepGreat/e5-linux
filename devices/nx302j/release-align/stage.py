#!/usr/bin/env python3
"""Stage NX302J release metadata, the shared OTA entry and a guarded update check."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import runpy
import stat
import sys
import tempfile
import time

def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != "nt":
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
UPSTREAM_ROOT = HERE.parents[2]
PROFILE = "nx302j"
OPENWRT = "25.12.5"
DEVICE_MODEL = "努比亚小牛 NX302J"
DEVICE_HOSTNAME = "Xiaoniu"
ADAPTATION = "nx302j-mobile-v1\n"
UPDATES = "usr/share/e5-infoscreen/updates.uc"
UPDATES_UPSTREAM = "usr/share/e5-infoscreen/updates.upstream.uc"
GUARD_SOURCE = HERE / "runtime/updates.uc"
GUARD_MARKER = b"// NX302J_RELEASE_UPDATE_GUARD_V1"
OTA_INPUTS = (
    "etc/init.d/unisoc-ota",
    "etc/rc.d/S06unisoc-ota",
    "usr/lib/unisoc-ota/engine.py",
    "usr/lib/unisoc-ota/rpc.py",
    "usr/lib/unisoc-ota/boot.py",
    "usr/lib/unisoc-ota/proxy.sh",
    "usr/lib/unisoc-ota/lz4raw-aarch64.so",
    "usr/lib/unisoc-ota/build.json",
    "usr/libexec/rpcd/unisoc-ota",
    "usr/share/rpcd/acl.d/unisoc-ota.json",
    "usr/share/luci/menu.d/unisoc-ota.json",
    "www/luci-static/resources/view/system/unisoc-ota.js",
    "www/luci-static/resources/unisoc-ota/errors.js",
)
OTA_RECOVERY_VERSION = "# unisoc-ota-recovery-v5"
OTA_RECOVERY_RUNTIME_MARKER = "ota_runtime=runtime"
OTA_RECOVERY_HOOK = r"""# unisoc-ota-recovery-v5
ota_recovery_fail() {
    log "stage=ota-recovery-failed reason=${1:-unknown} runtime=${ota_runtime:-runtime}"
    command -v persist >/dev/null 2>&1 && persist 2>/dev/null || :
    command -v restore_slot_a >/dev/null 2>&1 && restore_slot_a 2>/dev/null || :
    sync
    reboot -f
    exec /bin/sh
    exit 1
}
if [ -s /newroot/etc/unisoc-ota/journal.json ] && grep -Eq '"status":"(applying|rolling_back)"' /newroot/etc/unisoc-ota/journal.json; then
    touch /run/stay
    kill ${persist_job:-} ${timer_job:-} $(jobs -p) 2>/dev/null || :
    ota_ram=/run/unisoc-ota-recovery
    mkdir -p "$ota_ram"
    mount -t tmpfs -o mode=700 tmpfs "$ota_ram" || ota_recovery_fail tmpfs
    ota_runtime=runtime
    ota_backup=$(grep -Eo '"backup":"backup-[0-9][0-9]*"' /newroot/etc/unisoc-ota/journal.json | head -n 1 | sed -n 's/^"backup":"\([^"]*\)"$/\1/p')
    if [ -n "$ota_backup" ] && [ -d "/newroot/etc/unisoc-ota/$ota_backup/runtime/ota" ]; then
        ota_runtime="$ota_backup/runtime"
    fi
    cp -a "/newroot/etc/unisoc-ota/$ota_runtime/." "$ota_ram/" || ota_recovery_fail runtime
    mkdir -p "$ota_ram/target" "$ota_ram/dev" "$ota_ram/proc"
    mount --bind /newroot "$ota_ram/target" || ota_recovery_fail target
    mkdir -p "$ota_ram/target/dev"
    mount --bind /dev "$ota_ram/target/dev" || ota_recovery_fail target-dev
    mount --bind /dev "$ota_ram/dev" || ota_recovery_fail dev
    mount -t proc proc "$ota_ram/proc" || ota_recovery_fail proc
    chroot "$ota_ram" /usr/bin/python3 /ota/engine.py recover --root /target || ota_recovery_fail recover
    command -v write_misc_bc >/dev/null 2>&1 && write_misc_bc /etc/misc-bc-slot-b-trial.bin ota-recovery-rearm || ota_recovery_fail rearm
    sync
    reboot -f
    exec /bin/sh
    exit 1
fi"""
SECURE_DIRS = {"etc/unisoc-ota", "etc/unisoc-ota/builder"}
ACTIVE_OTA = {"preparing", "applying", "rolling_back"}


class StageError(ValueError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: object, *, ensure_ascii: bool = True) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=ensure_ascii) + "\n").encode("utf-8")


def _safe_relative(relative: str) -> PurePosixPath:
    path = PurePosixPath(relative)
    if (
        not relative
        or path.is_absolute()
        or any(part in ("", ".", "..") for part in path.parts)
        or "\\" in relative
    ):
        raise StageError(f"Unsafe staged path: {relative}")
    return path


def _target(root: Path, relative: str) -> Path:
    return root.joinpath(*_safe_relative(relative).parts)


def _assert_parents(root: Path, relative: str) -> Path:
    target = _target(root, relative)
    current = root
    for part in _safe_relative(relative).parts[:-1]:
        current /= part
        if current.is_symlink():
            raise StageError(f"Symlink parent is not allowed: {current.relative_to(root).as_posix()}")
        if current.exists() and not current.is_dir():
            raise StageError(f"Parent is not a directory: {current.relative_to(root).as_posix()}")
    return target


def _read_regular(root: Path, relative: str) -> bytes | None:
    target = _assert_parents(root, relative)
    if target.is_symlink():
        raise StageError(f"Symlink target is not allowed: {relative}")
    if not target.exists():
        return None
    if not target.is_file():
        raise StageError(f"Target is not a regular file: {relative}")
    return target.read_bytes()


def _check_root(root: Path) -> tuple[Path, bytes, dict]:
    if not root.is_dir():
        raise StageError("Offline root is not a directory")
    resolved = root.resolve()
    if resolved == Path(resolved.anchor):
        raise StageError("Refusing to stage onto a filesystem root")
    if os.name != "nt" and resolved == Path("/"):
        raise StageError("Refusing to stage onto the running root")

    marker = _read_regular(resolved, "etc/e5/device-profile")
    if marker is None or marker.strip() != PROFILE.encode("ascii"):
        raise StageError("Offline root is not an NX302J root")

    journal = _read_regular(resolved, "etc/unisoc-ota/journal.json")
    if journal is not None:
        try:
            value = json.loads(journal.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise StageError("OTA journal is not valid JSON") from error
        if isinstance(value, dict) and value.get("status") in ACTIVE_OTA:
            raise StageError("Offline root has an unfinished OTA transaction")

    profile_path = UPSTREAM_ROOT / "devices/nx302j/profile.json"
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise StageError(f"Cannot read NX302J profile: {profile_path}") from error
    if not isinstance(profile, dict) or profile.get("profile") != PROFILE:
        raise StageError("NX302J profile metadata is invalid")
    return resolved, marker, profile


def _kernel_release(root: Path, explicit: str | None, profile: dict) -> str:
    value = explicit
    if value is None:
        candidates = []
        modules = root / "lib/modules"
        if modules.is_dir() and not modules.is_symlink():
            candidates = sorted(
                item.name
                for item in modules.iterdir()
                if item.is_dir() and not item.is_symlink() and "-nx302j-" in item.name
            )
        if len(candidates) == 1:
            value = candidates[0]
        elif not candidates:
            value = profile.get("kernel_release")
    if not isinstance(value, str) or "-nx302j-" not in value:
        raise StageError("Kernel release must identify the NX302J profile")
    return value


def _release_identity(
    repo: Path,
    kernel_release: str,
    openwrt: str,
    epoch: int,
    version: str | None,
) -> dict:
    tool = UPSTREAM_ROOT / "tools/release-identity.py"
    identify = runpy.run_path(str(tool))["identify"]
    info = identify(
        repo,
        PROFILE,
        kernel_release,
        openwrt,
        epoch=epoch,
        version=version,
    )
    required = {
        "format",
        "private_version",
        "image_version",
        "package_name",
        "profile",
        "openwrt",
        "kernel_release",
        "source_commit",
        "source_fingerprint",
        "source_dirty",
        "build_epoch",
        "build_time_utc",
    }
    if set(info) != required or info["profile"] != PROFILE:
        raise StageError("Upstream release identity returned an unexpected schema")
    if info["format"] != 1 or info["kernel_release"] != kernel_release:
        raise StageError("Upstream release identity disagrees with requested release")
    return info


def _build_info(
    release: dict,
    profile: dict,
    image_form: str,
) -> dict:
    return {
        "private_version": release["private_version"],
        "source_fingerprint": release["source_fingerprint"],
        "name": release["package_name"],
        "profile": PROFILE,
        "source_commit": release["source_commit"],
        "source_dirty": release["source_dirty"],
        "build_epoch": release["build_epoch"],
        "build_time_utc": release["build_time_utc"],
        "kernel_release": release["kernel_release"],
        "openwrt": release["openwrt"],
        "image_form": image_form,
        "build_type": "offline release metadata staging; no image or installer assembled",
        "image_assembled": False,
        "installer_assembled": False,
        "ota_payload_assembled": False,
        "release_ready": bool(profile.get("release_ready", False)),
        "hardware_validation": "not validated; offline metadata only",
    }


def _feature_port(existing: bytes | None, profile: dict) -> dict:
    value: dict = {}
    if existing is not None:
        try:
            parsed = json.loads(existing.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise StageError("Existing feature-port.json is invalid") from error
        if not isinstance(parsed, dict):
            raise StageError("Existing feature-port.json is not an object")
        value = parsed
    value.update(
        profile=PROFILE,
        schema=1,
        status="release-metadata-staged",
        release_ready=bool(profile.get("release_ready", False)),
        hardware_validation="not validated; offline metadata only",
    )
    return value


def _stabilize_ota_runtime(
    files: dict[str, tuple[bytes, int]],
) -> None:
    """Keep OTA recovery able to find the per-transaction runtime after reboot.

    The pinned openwrt-tools runtime stores the isolated recovery runtime in
    ``etc/unisoc-ota/backup-<id>/runtime`` while its boot hook and manual
    rollback helper still look for the retired ``etc/unisoc-ota/runtime``
    path.  Patch the generated NX302J root in place without modifying the
    openwrt-tools submodule.
    """
    boot_name = "usr/lib/unisoc-ota/boot.py"
    rpc_name = "usr/lib/unisoc-ota/rpc.py"
    for name in (boot_name, rpc_name):
        if name not in files:
            raise StageError(f"Upstream OTA staging missed {name}")

    boot, boot_mode = files[boot_name]
    boot_text = boot.decode("utf-8").replace("\r\n", "\n")
    hook_open = "HOOK = '''\n"
    hook_close = "\n'''\n"
    hook_start = boot_text.find(hook_open)
    if hook_start < 0:
        raise StageError("Cannot locate upstream OTA recovery hook")
    body_start = hook_start + len(hook_open)
    body_end = boot_text.find(hook_close, body_start)
    if body_end < 0:
        raise StageError("Cannot locate upstream OTA recovery hook terminator")
    boot_text = (
        boot_text[:hook_start]
        + "HOOK = r'''\n"
        + OTA_RECOVERY_HOOK
        + boot_text[body_end:]
    )

    old_guard_check = (
        "        self.needs_guard = ('# unisoc-ota-recovery-v2' not in self.init or\n"
        "                            'mount --bind /dev \"$ota_ram/target/dev\"' not in self.init)\n"
    )
    new_guard_check = (
        f"        self.needs_guard = ('{OTA_RECOVERY_VERSION}' not in self.init or\n"
        f"                            '{OTA_RECOVERY_RUNTIME_MARKER}' not in self.init)\n"
    )
    if boot_text.count(old_guard_check) != 1:
        raise StageError("Cannot locate upstream OTA guard freshness check")
    boot_text = boot_text.replace(old_guard_check, new_guard_check)

    old_migration = """        if '# unisoc-ota-recovery-v2' in init:
            old = '    mount --bind /newroot "$ota_ram/target" || exec /bin/sh'
            if 'mount --bind /dev "$ota_ram/target/dev"' not in init:
                if init.count(old) != 1: raise ValueError('Cannot migrate existing boot recovery hook')
                init = init.replace(old, old+'\\n    mount --bind /dev "$ota_ram/target/dev" || exec /bin/sh')
        else:
            anchor = ("log 'stage=switch-root platform=u30pro'" if
                      '# U30PRO-MU300 storage bootstrap' in init else
                      '    log "stage=switch-root root=')
            if init.count(anchor) != 1: raise ValueError('Cannot locate boot recovery hook')
            init = init.replace(anchor, HOOK+'\\n'+anchor)
"""
    new_migration = f"""        if ('{OTA_RECOVERY_VERSION}' not in init or
                '{OTA_RECOVERY_RUNTIME_MARKER}' not in init):
            anchor = ("log 'stage=switch-root platform=u30pro'" if
                      '# U30PRO-MU300 storage bootstrap' in init else
                      '    log "stage=switch-root root=')
            if init.count(anchor) != 1: raise ValueError('Cannot locate boot recovery hook')
            marker = next((tag for tag in ('{OTA_RECOVERY_VERSION}', '# unisoc-ota-recovery-v4', '# unisoc-ota-recovery-v3', '# unisoc-ota-recovery-v2')
                           if tag in init), None)
            if marker:
                if init.count(marker) != 1: raise ValueError('Duplicate boot recovery hook')
                start = init.index(marker)
                end = init.index(anchor, start)
                init = init[:start] + HOOK.lstrip('\\n') + '\\n' + init[end:]
            else:
                init = init.replace(anchor, HOOK+'\\n'+anchor)
"""
    if boot_text.count(old_migration) != 1:
        raise StageError("Cannot locate upstream OTA guard migration")
    boot_text = boot_text.replace(old_migration, new_migration)
    files[boot_name] = (boot_text.encode("utf-8"), boot_mode)

    rpc, rpc_mode = files[rpc_name]
    rpc_text = rpc.decode("utf-8").replace("\r\n", "\n")
    old_rollback_source = "        source = STATE/runtime\n"
    if rpc_text.count(old_rollback_source) != 1:
        raise StageError("Cannot locate upstream OTA rollback runtime path")
    rpc_text = rpc_text.replace(old_rollback_source, "        source = STATE / runtime\n")
    files[rpc_name] = (rpc_text.encode("utf-8"), rpc_mode)


def _ota_plan() -> tuple[set[str], dict[str, tuple[bytes, int]], dict[str, str]]:
    stage_tool = UPSTREAM_ROOT / "installer/stage-ota.py"
    for relative in (
        "installer/stage-ota.py",
        "installer/ota-native/lz4raw-aarch64.so",
        "installer/ota-native/build.json",
    ):
        if not (UPSTREAM_ROOT / relative).is_file():
            raise StageError(f"Missing upstream OTA input: {relative}")
    with tempfile.TemporaryDirectory(prefix="nx302j-release-ota-") as temporary:
        temp_root = Path(temporary) / "root"
        temp_root.mkdir()
        runpy.run_path(str(stage_tool))["stage"](temp_root)
        directories: set[str] = set()
        files: dict[str, tuple[bytes, int]] = {}
        links: dict[str, str] = {}
        for path in sorted(temp_root.rglob("*")):
            relative = path.relative_to(temp_root).as_posix()
            if path.is_symlink():
                links[relative] = os.readlink(path)
            elif path.is_dir():
                directories.add(relative)
            elif path.is_file():
                files[relative] = (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
        for relative in OTA_INPUTS:
            if relative not in files and relative not in links:
                raise StageError(f"Upstream OTA staging missed {relative}")
        engine = files["usr/lib/unisoc-ota/engine.py"][0]
        if b"'etc/e5-nv'" not in engine or b"INDEX_RUNTIME" not in engine:
            raise StageError("Upstream OTA engine is missing protected-path or index support")
        rpc = files["usr/lib/unisoc-ota/rpc.py"][0]
        for method in (b"'generate'", b"'inspect_begin'", b"'discard_generated'"):
            if method not in rpc:
                raise StageError(f"Upstream OTA RPC is missing {method.decode()}")
        acl = json.loads(files["usr/share/rpcd/acl.d/unisoc-ota.json"][0].decode("utf-8"))
        grants = acl["luci-app-unisoc-ota"]
        if "generate" not in grants["write"]["ubus"]["unisoc-ota"]:
            raise StageError("Upstream OTA ACL lacks generated-patch permissions")
        _stabilize_ota_runtime(files)
        return directories, files, links


def _upstream_updates(root: Path, guard: bytes) -> bytes:
    current = _read_regular(root, UPDATES)
    backup = _read_regular(root, UPDATES_UPSTREAM)
    marker = GUARD_MARKER[: len(GUARD_MARKER)]
    if current is not None and current.startswith(marker):
        source = backup
    elif current is not None:
        source = current
    else:
        source = backup
    if source is None:
        raise StageError("Missing upstream e5-infoscreen updates.uc")
    if source.startswith(marker) or not source.strip():
        raise StageError("Upstream updates.uc backup is invalid")
    if guard.startswith(marker) is False:
        raise StageError("Release update guard source is not marked")
    return source.replace(b"\r\n", b"\n")


def _plan(
    root: Path,
    repo: Path,
    kernel_release: str,
    openwrt: str,
    epoch: int,
    version: str | None,
    image_form: str | None,
    profile: dict,
) -> tuple[
    dict,
    set[str],
    dict[str, tuple[bytes, int]],
    dict[str, str],
]:
    release = _release_identity(repo, kernel_release, openwrt, epoch, version)
    existing_form = _read_regular(root, "etc/e5/image-form")
    if image_form is None:
        if existing_form is not None:
            form = existing_form.decode("ascii", "strict").strip()
        else:
            form = "standalone"
    else:
        form = image_form.strip()
    if not form or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in form):
        raise StageError("Invalid image-form value")

    existing_feature = _read_regular(root, "etc/e5/feature-port.json")
    feature = _feature_port(existing_feature, profile)
    build = _build_info(release, profile, form)
    guard = GUARD_SOURCE.read_bytes().replace(b"\r\n", b"\n")
    upstream_updates = _upstream_updates(root, guard)

    regular: dict[str, tuple[bytes, int]] = {
        "etc/e5/device-model": ((DEVICE_MODEL + "\n").encode("utf-8"), 0o644),
        "etc/e5/device-hostname": ((DEVICE_HOSTNAME + "\n").encode("ascii"), 0o644),
        "etc/e5/image-form": ((form + "\n").encode("ascii"), 0o644),
        "etc/e5/image-version": ((release["image_version"] + "\n").encode("ascii"), 0o644),
        "etc/e5/release.json": (_json_bytes(release), 0o644),
        "etc/e5/build.json": (_json_bytes(build, ensure_ascii=False), 0o644),
        "etc/e5/build-time": ((str(release["build_epoch"]) + "\n").encode("ascii"), 0o644),
        "etc/e5/feature-port.json": (_json_bytes(feature, ensure_ascii=False), 0o644),
        "usr/share/e5-infoscreen/ADAPTATION": (ADAPTATION.encode("ascii"), 0o644),
        UPDATES_UPSTREAM: (upstream_updates, 0o644),
        UPDATES: (guard, 0o644),
    }
    directories: set[str] = {
        "etc",
        "etc/e5",
        "usr",
        "usr/share",
        "usr/share/e5-infoscreen",
    }
    ota_dirs, ota_files, ota_links = _ota_plan()
    directories.update(ota_dirs)
    for relative, value in ota_files.items():
        if relative in regular and regular[relative] != value:
            raise StageError(f"OTA staging conflicts with release metadata: {relative}")
        regular[relative] = value
    for relative in ota_links:
        if relative in regular:
            raise StageError(f"OTA symlink conflicts with regular file: {relative}")
    return release, directories, regular, ota_links


def _preflight(
    root: Path,
    directories: set[str],
    regular: dict[str, tuple[bytes, int]],
    links: dict[str, str],
) -> None:
    for relative in sorted(directories, key=lambda value: (len(PurePosixPath(value).parts), value)):
        target = _assert_parents(root, relative)
        if target.is_symlink() or target.exists() and not target.is_dir():
            raise StageError(f"Directory target is unsafe: {relative}")
    for relative in sorted(regular):
        target = _assert_parents(root, relative)
        if target.is_symlink() or target.exists() and not target.is_file():
            raise StageError(f"File target is unsafe: {relative}")
    for relative in sorted(links):
        target = _assert_parents(root, relative)
        if target.exists() and not target.is_symlink():
            raise StageError(f"Symlink target is occupied: {relative}")


def _atomic_write(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _set_symlink(path: Path, target: str) -> None:
    if os.name == "nt":
        if os.path.lexists(path):
            path.unlink()
        os.symlink(target, path)
        return
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if os.path.lexists(temporary):
        os.unlink(temporary)
    os.symlink(target, temporary)
    try:
        _replace_file(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _restore(
    root: Path,
    originals: dict[str, tuple | None],
    created_dirs: list[str],
) -> None:
    for relative, original in reversed(list(originals.items())):
        target = _target(root, relative)
        if original is None:
            if os.path.lexists(target):
                target.unlink()
            continue
        kind = original[0]
        if os.path.lexists(target):
            if target.is_dir() and not target.is_symlink():
                continue
            target.unlink()
        if kind == "file":
            _atomic_write(target, original[1], original[2])
        else:
            _set_symlink(target, original[1])
    for relative in reversed(created_dirs):
        target = _target(root, relative)
        try:
            target.rmdir()
        except OSError:
            pass


def _apply(
    root: Path,
    directories: set[str],
    regular: dict[str, tuple[bytes, int]],
    links: dict[str, str],
) -> tuple[list[str], list[str]]:
    created_dirs: list[str] = []
    originals: dict[str, tuple | None] = {}
    changed: list[str] = []
    for relative in sorted(regular):
        target = _target(root, relative)
        originals[relative] = (
            ("file", target.read_bytes(), stat.S_IMODE(target.stat().st_mode))
            if target.exists()
            else None
        )
    for relative in sorted(links):
        target = _target(root, relative)
        originals[relative] = (
            ("symlink", os.readlink(target)) if target.is_symlink() else None
        )
    try:
        for relative in sorted(
            directories,
            key=lambda value: (len(PurePosixPath(value).parts), value),
        ):
            target = _target(root, relative)
            if target.exists():
                continue
            target.mkdir(mode=0o700 if relative in SECURE_DIRS else 0o755)
            created_dirs.append(relative)
        for relative, (data, mode) in sorted(regular.items()):
            target = _target(root, relative)
            current = originals[relative]
            same = (
                current is not None
                and current[0] == "file"
                and current[1] == data
                and (os.name == "nt" or current[2] == mode)
            )
            if same:
                continue
            _atomic_write(target, data, mode)
            changed.append(relative)
        for relative, desired in sorted(links.items()):
            target = _target(root, relative)
            current = originals[relative]
            if current is not None and current[0] == "symlink" and current[1] == desired:
                continue
            _set_symlink(target, desired)
            changed.append(relative)
    except BaseException:
        _restore(root, originals, created_dirs)
        raise
    return sorted(changed), created_dirs


def stage(
    root: Path | str,
    *,
    repo: Path | str | None = None,
    kernel_release: str | None = None,
    openwrt: str = OPENWRT,
    epoch: int | None = None,
    version: str | None = None,
    image_form: str | None = None,
) -> dict:
    """Stage release metadata, the installer OTA runtime and the update guard."""

    root_path, _, profile = _check_root(Path(root))
    repo_path = (UPSTREAM_ROOT if repo is None else Path(repo)).resolve()
    release_name = _kernel_release(root_path, kernel_release, profile)
    build_epoch = int(time.time() if epoch is None else epoch)
    if build_epoch <= 0:
        raise StageError("Build epoch must be positive")
    if not isinstance(openwrt, str) or not openwrt.strip():
        raise StageError("OpenWrt version must not be empty")
    release, directories, regular, links = _plan(
        root_path,
        repo_path,
        release_name,
        openwrt,
        build_epoch,
        version,
        image_form,
        profile,
    )
    _preflight(root_path, directories, regular, links)
    changed, created = _apply(root_path, directories, regular, links)
    ota_files = sorted(
        relative
        for relative in (*regular.keys(), *links.keys())
        if relative.startswith(
            (
                "etc/init.d/unisoc-ota",
                "etc/rc.d/S06unisoc-ota",
                "usr/lib/unisoc-ota/",
                "usr/libexec/rpcd/unisoc-ota",
                "usr/share/rpcd/acl.d/unisoc-ota.json",
                "usr/share/luci/menu.d/unisoc-ota.json",
                "www/luci-static/resources/view/system/unisoc-ota.js",
                "www/luci-static/resources/unisoc-ota/",
            )
        )
    )
    metadata = sorted(
        relative
        for relative in (*regular.keys(), *links.keys())
        if relative not in ota_files
    )
    return {
        "profile": PROFILE,
        "root": str(root_path),
        "release": release,
        "metadata_files": metadata,
        "ota_files": ota_files,
        "changed": changed,
        "created_dirs": sorted(created),
        "release_json_sha256": _sha256(regular["etc/e5/release.json"][0]),
        "ota_engine_sha256": _sha256(regular["usr/lib/unisoc-ota/engine.py"][0]),
        "update_guard_sha256": _sha256(regular[UPDATES][0]),
        "deployment_performed": False,
        "installer_built": False,
        "ota_installed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=UPSTREAM_ROOT)
    parser.add_argument("--kernel-release")
    parser.add_argument("--openwrt", default=OPENWRT)
    parser.add_argument("--epoch", type=int)
    parser.add_argument("--version")
    parser.add_argument("--image-form")
    args = parser.parse_args()
    try:
        report = stage(
            args.root,
            repo=args.repo,
            kernel_release=args.kernel_release,
            openwrt=args.openwrt,
            epoch=args.epoch,
            version=args.version,
            image_form=args.image_form,
        )
    except (OSError, StageError, ValueError) as error:
        print(f"release-align staging refused: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
