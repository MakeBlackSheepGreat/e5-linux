#!/usr/bin/env python3
"""Build and stage the deterministic NX302J LuCI alignment overlay.

The component is offline. It reads pinned upstream Git blobs from commit
e12e6b0, NX302J's bounded boot-control files, the shared read-only e5-nv
board adapter, and the local read-only NV view asset. It never contacts a
device, network, rpcd, ubus, or a raw NV/block device.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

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



HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
E5_ROOT = HERE.parents[2]
UPSTREAM_COMMIT = "e12e6b0e0547cc3f54ddcdc0989f7214f15a9501"
UPSTREAM_PLUGIN = "openwrt/luci-app-t551m"
BOOT_ROOT = NX_ROOT / "boot-compat" / "root"
NV_COMPAT_ROOT = NX_ROOT / "nv-compat"

PROFILE = "nx302j"
PROFILE_MARKER = "etc/e5/device-profile"
RC_LINK = "etc/rc.d/S99e5-boot-ok"
RC_TARGET = "../init.d/e5-boot-ok"
LEGACY_RC_LINK = "etc/rc.d/S99nx-boot-default"
LEGACY_RC_TARGET = "../init.d/nx-boot-default"
MAX_FILE_BYTES = 256 * 1024


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


class StageError(ValueError):
    """A safe, user-facing staging rejection."""


# The seven source files are the reviewed NX302J boot-control implementation.
BOOT_FILES: dict[str, tuple[str, int]] = {
    "usr/libexec/nx-boot-compat/nx-next-boot": (
        "f5525730180c7a79f0e498ecb5a555e2b7c71e8f53e7b15c38f731ba74eb1075",
        0o755,
    ),
    "usr/libexec/nx-boot-compat/nxboot.uc": (
        "618b7127b92a44e46ea1e811802162c3689f563530c93452e3c0cd3ea7e6196d",
        0o644,
    ),
    "etc/init.d/e5-boot-ok": (
        "baa57950d13f7b62063bc5556487a5d9e2eb4d9442218299601e6976f2ff2530",
        0o755,
    ),
    "usr/libexec/rpcd/nxboot": (
        "c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432",
        0o755,
    ),
    "usr/share/luci/menu.d/luci-app-nxboot.json": (
        "28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e",
        0o644,
    ),
    "usr/share/rpcd/acl.d/luci-app-nxboot.json": (
        "e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5",
        0o644,
    ),
    "www/luci-static/resources/view/nxboot/switch.js": (
        "cce4222de2ac41c0aa6fc11c5e6a898a03d131fc279e3acc75431ca6787f9698",
        0o644,
    ),
}

LEGACY_BOOT_FILES: dict[str, frozenset[str]] = {
    "etc/init.d/nx-boot-default": frozenset({
        "92a10b9d0f7aa811489ac8bac5ed1b64c06ad286059e71835c8e3a0194d3cb12",
        "635a43f4913e333ea36e409ef9570a193c2ef7fd5cfb00405bb6268805a0eef8",
        "8b99a5e604db9cb35ba65bd51e49b5cd85de927cdc16c73fe3a90abe920da25d",
    }),
    "usr/libexec/nx-boot-compat/boot-default.uc": frozenset({
        "03a4312390c434fd255c2a19f1ea4a1494b2dce20fa5e26ae711f69a64f8bfc5",
        "d658f475a33b73f040322a0e8add293670ad566c5ec9ce1ea4fed129d7f2f33a",
    }),
}

# Board-required read-only NV adapter reused from nv-compat after hash validation.
SAFE_HELPERS: dict[str, tuple[Path, str, int]] = {
    "usr/libexec/rpcd/e5-nv": (
        NV_COMPAT_ROOT / "e5_nv.py",
        "92505bcebcb8cd8848d32631287bc6ff830b2990d2cb669bce216c2ab62b5367",
        0o755,
    ),
    "usr/share/rpcd/acl.d/e5-nv.json": (
        NV_COMPAT_ROOT / "acl.json",
        "daafbf77eb143680b67fd510f41a15649015dc575e9fee886be8ec3aadea2770",
        0o644,
    ),
}

NV_VIEW_SOURCE = HERE / "assets" / "nv-readonly.js"
NV_VIEW_TARGET = "www/luci-static/resources/view/mu300/nv.js"

# Raw Git blob SHA-256 at e12e6b0.  All selected blobs are LF in Git.
UPSTREAM_FILES: dict[str, tuple[str, str, int]] = {
    "cpu_helper": (
        "root/usr/libexec/rpcd/e5-cpu",
        "f9df61313aa58b6ef3659f1c0e2a0fcd354a170fe7290451153a9ae1ca52ed04",
        0o755,
    ),
    "cpu_backend": (
        "root/usr/libexec/unisoc-modem/cpu-control",
        "26e0ea264c1829c7a7c2fabe846e9dc6e03f6f6c4ebc74f847c83141e9bf86a3",
        0o755,
    ),
    "cpu_view": (
        "htdocs/luci-static/resources/view/mu300/cpu.js",
        "722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3",
        0o644,
    ),
    "forward_view": (
        "htdocs/luci-static/resources/view/mu300/forward.js",
        "348f18a4ca28dcf11c666d8636bbec5d492f71e7de789f1cb2258dc5e081329b",
        0o644,
    ),
    "forward_css": (
        "htdocs/luci-static/resources/view/mu300/forward.css",
        "07375ba1777753ba02572fa93d317de9fdc084e4739190c665776f80c3058ca9",
        0o644,
    ),
    "cpu_menu": (
        "root/usr/share/luci/menu.d/e5-cpu.json",
        "f9981196f59809cc33faf43b39d98b9a90f1d0e9fec92c1f3c4bb8c4b6d0c2b1",
        0o644,
    ),
    "cpu_acl": (
        "root/usr/share/rpcd/acl.d/e5-cpu.json",
        "eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7",
        0o644,
    ),
    "nv_menu": (
        "root/usr/share/luci/menu.d/e5-nv.json",
        "12de7f651d968339a74cf058ce0e4d5740c835824df8fb7d58b4ef71e10ebf70",
        0o644,
    ),
}

TARGETS = {
    "cpu_helper": "usr/libexec/rpcd/e5-cpu",
    "cpu_backend": "usr/libexec/unisoc-modem/cpu-control",
    "cpu_view": "www/luci-static/resources/view/mu300/cpu.js",
    "forward_view": "www/luci-static/resources/view/mu300/forward.js",
    "forward_css": "www/luci-static/resources/view/mu300/forward.css",
    "cpu_menu": "usr/share/luci/menu.d/e5-cpu.json",
    "cpu_acl": "usr/share/rpcd/acl.d/e5-cpu.json",
    "nv_menu": "usr/share/luci/menu.d/e5-nv.json",
}

# SHA-256 values of existing files that this overlay is allowed to replace.
# Values are checked in both raw and LF-normalised form.  Unknown content is
# rejected rather than overwritten.
ALLOWED_EXISTING: dict[str, set[str]] = {
    RC_LINK: set(),
}
for _target in BOOT_FILES:
    ALLOWED_EXISTING[_target] = set()
for _target, (_source, _digest, _mode) in SAFE_HELPERS.items():
    ALLOWED_EXISTING[_target] = set()
for _key, _target in TARGETS.items():
    ALLOWED_EXISTING[_target] = set()

# Known deployed upstream, retired NX compatibility, and current NX blobs that
# may be upgraded.
ALLOWED_EXISTING.update(
    {
        "usr/libexec/rpcd/e5-cpu": {
            "ab893f831bc1bb53fd64d06b477e3d6b1ac483489eef85b4696cc024209ad565",
        },
        "usr/share/rpcd/acl.d/e5-cpu.json": {
            "eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7",
        },
        "usr/share/luci/menu.d/e5-cpu.json": {
            "f9981196f59809cc33faf43b39d98b9a90f1d0e9fec92c1f3c4bb8c4b6d0c2b1",
        },
        "www/luci-static/resources/view/mu300/cpu.js": {
            "39ae5408e327b920dfdad103ceda59cd9e69dd718f81d3fc3a8db4c4016ef485",
            "3d995e85bdb827c5c1c021cfa9785a7d997b0676d6530dd5ebae49e3e50e199a",
            "722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3",
        },
        "usr/libexec/rpcd/e5-nv": {
            "db7ccb8d51abb7928fd74d5f4ec285d4a93674247e8eaa4ad20d9d2e49d37ab3",
        },
        "usr/share/rpcd/acl.d/e5-nv.json": {
            "015d7100cddb0f1dcef1c50e2cbc2968db87561166e2749e9d3fd79bff5ab54b",
        },
        "usr/share/luci/menu.d/e5-nv.json": {
            "12de7f651d968339a74cf058ce0e4d5740c835824df8fb7d58b4ef71e10ebf70",
        },
        "www/luci-static/resources/view/mu300/nv.js": {
            "1829b3c79843dc38865745261abc30cff41c648f6f3bd23d9f59f19ec6cdc29a",
        },
        "www/luci-static/resources/view/mu300/forward.js": {
            "348f18a4ca28dcf11c666d8636bbec5d492f71e7de789f1cb2258dc5e081329b",
            "05d9743cb18f9d35f06ac96f79059a18ee050a943263d3d1074e86f18043eaf6",
        },
        "www/luci-static/resources/view/mu300/forward.css": {
            "07375ba1777753ba02572fa93d317de9fdc084e4739190c665776f80c3058ca9",
        },
    }
)


def _read_source(path: Path, label: str, expected: str, *, lf: bool = True) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise StageError("Missing " + label)
    data = path.read_bytes()
    if not data or b"\x00" in data or len(data) > MAX_FILE_BYTES:
        raise StageError("Invalid " + label)
    if lf:
        data = _lf(data)
    actual = _sha256(data)
    if actual != expected:
        raise StageError(
            "Hash mismatch for " + label + ": expected " + expected + ", found " + actual
        )
    return data


def _git_blob(relative: str, expected: str) -> bytes:
    label = "upstream " + relative
    object_name = UPSTREAM_COMMIT + ":" + UPSTREAM_PLUGIN + "/" + relative
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        completed = subprocess.run(
            ["git", "-C", str(E5_ROOT), "cat-file", "blob", object_name],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
    except OSError as error:
        raise StageError("Cannot run local git for pinned upstream blobs") from error
    if completed.returncode != 0 or not completed.stdout:
        raise StageError(
            "Missing pinned upstream blob at "
            + UPSTREAM_COMMIT
            + ": "
            + relative
        )
    raw = completed.stdout
    actual = _sha256(raw)
    if actual != expected:
        raise StageError(
            "Pinned upstream hash mismatch for "
            + relative
            + ": expected "
            + expected
            + ", found "
            + actual
        )
    return _lf(raw)


def _patch_forward(data: bytes) -> bytes:
    old = b"group: 'SMS'"
    new = b"group: 'NX302J'"
    if data.count(old) != 1 or new in data:
        raise StageError("Unexpected upstream forward view identity marker")
    patched = data.replace(old, new, 1)
    # Keep the rest of the upstream view unchanged and retain the NX brand.
    if _sha256(patched) != FORWARD_OUTPUT_SHA256:
        raise StageError("Patched forward view hash mismatch")
    return patched


def _validate_nv_view(data: bytes) -> bytes:
    if _sha256(data) != NV_VIEW_SHA256:
        raise StageError("Read-only NV view asset hash mismatch")
    text = data.decode("utf-8")
    if text.count("rpc.declare") != 1 or "method: 'status'" not in text:
        raise StageError("Read-only NV view must declare only e5-nv.status")
    if "object: 'e5-nv'" not in text:
        raise StageError("Read-only NV view must target e5-nv")
    for token in (
        "method: 'preview'",
        "method: 'sync'",
        "method: 'backups'",
        "method: 'delete_backup'",
        "method: 'compress_backup'",
        "method: 'manual_backup'",
        "method: 'prepare_download'",
        "rpc.declare({object: 'e5-nv',method:",
    ):
        if token in text:
            raise StageError("Forbidden NV operation in read-only view: " + token)
    return data


def _validate_safe_acl(data: bytes) -> None:
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise StageError("Invalid safe e5-nv ACL") from error
    if set(document) != {"e5-nv"} or set(document["e5-nv"]) - {"description", "read", "write"}:
        raise StageError("Safe e5-nv ACL has unexpected grants")
    group = document["e5-nv"]
    if group.get("read") != {"ubus": {"e5-nv": ["status"]}}:
        raise StageError("Safe e5-nv ACL must allow only status reads")
    if group.get("write") != {}:
        raise StageError("Safe e5-nv ACL must not allow writes")


def _validate_json_targets(outputs: dict[str, tuple[bytes, int]]) -> None:
    for target in (
        "usr/share/luci/menu.d/e5-cpu.json",
        "usr/share/rpcd/acl.d/e5-cpu.json",
        "usr/share/luci/menu.d/e5-nv.json",
        "usr/share/rpcd/acl.d/e5-nv.json",
    ):
        try:
            value = json.loads(outputs[target][0].decode("utf-8"))
        except (KeyError, UnicodeError, json.JSONDecodeError) as error:
            raise StageError("Invalid JSON target: " + target) from error
        if not isinstance(value, dict) or not value:
            raise StageError("Empty JSON target: " + target)
    cpu_acl = json.loads(outputs["usr/share/rpcd/acl.d/e5-cpu.json"][0])
    if cpu_acl.get("e5-cpu", {}).get("read", {}).get("ubus", {}).get("e5-cpu") != ["get"]:
        raise StageError("Unexpected minimal e5-cpu read ACL")
    if cpu_acl.get("e5-cpu", {}).get("write", {}).get("ubus", {}).get("e5-cpu") != ["apply", "reset"]:
        raise StageError("Unexpected minimal e5-cpu write ACL")


def build_outputs() -> tuple[dict[str, tuple[bytes, int]], dict[str, str]]:
    """Return target -> (bytes, mode), plus symlink target map."""
    outputs: dict[str, tuple[bytes, int]] = {}

    for target, (digest, mode) in BOOT_FILES.items():
        data = _read_source(BOOT_ROOT / target, "NX boot source " + target, digest)
        outputs[target] = (data, mode)
    for target, (source, digest, mode) in SAFE_HELPERS.items():
        data = _read_source(source, "NX safe helper " + target, digest)
        if target.endswith("/e5-nv") and not data.startswith(b"#!/usr/bin/python3\n"):
            raise StageError("Unexpected helper shebang: " + target)
        outputs[target] = (data, mode)
    _validate_safe_acl(outputs["usr/share/rpcd/acl.d/e5-nv.json"][0])

    upstream: dict[str, bytes] = {}
    for key, (relative, digest, mode) in UPSTREAM_FILES.items():
        data = _git_blob(relative, digest)
        upstream[key] = data
        outputs[TARGETS[key]] = (data, mode)
    if not outputs["usr/libexec/rpcd/e5-cpu"][0].startswith(b"#!/bin/sh\n"):
        raise StageError("Unexpected upstream e5-cpu helper")

    outputs[TARGETS["forward_view"]] = (_patch_forward(upstream["forward_view"]), 0o644)
    nv_view = _validate_nv_view(_read_source(NV_VIEW_SOURCE, "read-only NV view", NV_VIEW_SHA256))
    outputs[NV_VIEW_TARGET] = (nv_view, 0o644)
    _validate_json_targets(outputs)

    if len(outputs) != EXPECTED_FILE_COUNT:
        raise StageError(
            "Unexpected output count: expected "
            + str(EXPECTED_FILE_COUNT)
            + ", found "
            + str(len(outputs))
        )
    symlinks = {RC_LINK: RC_TARGET}
    return outputs, symlinks


def _relative(name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise StageError("Unsafe offline-root path: " + name)
    return path


def _check_components(
    root: Path, name: str, *, output: bool, allow_final_link: bool = False
) -> Path:
    relative = _relative(name)
    path = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise StageError("Refusing symlink in offline-root path: " + name)
        if current.exists() and not current.is_dir():
            raise StageError("Offline-root path is not a directory: " + name)
    if path.is_symlink() and not allow_final_link:
        raise StageError("Refusing to replace symlink at " + name)
    if output and path.exists() and not path.is_file():
        raise StageError("Refusing to replace non-file at " + name)
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise StageError("Path escapes offline root: " + name)
    return path


def _check_root(root: Path) -> Path:
    if not root.exists() or not root.is_dir():
        raise StageError("Offline root does not exist or is not a directory")
    resolved = root.resolve()
    if resolved == Path(resolved.anchor):
        raise StageError("Refusing to stage the host filesystem root; use an offline root")
    marker = _check_components(resolved, PROFILE_MARKER, output=False)
    if not marker.is_file():
        raise StageError("Missing offline NX302J profile: " + PROFILE_MARKER)
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        raise StageError("Cannot read offline NX302J profile") from error
    if profile != PROFILE:
        raise StageError("Offline root profile is " + (profile or "<empty>") + ", expected " + PROFILE)
    return resolved


def _known_existing(target: str, data: bytes, expected: bytes) -> bool:
    if data == expected:
        return True
    raw_sha = _sha256(data)
    lf_sha = _sha256(_lf(data))
    allowed = ALLOWED_EXISTING.get(target, set())
    if raw_sha in allowed or lf_sha in allowed:
        return True
    # A previously staged target must always be idempotent even if its hash was
    # not listed separately.
    return raw_sha == _sha256(expected) or lf_sha == _sha256(_lf(expected))


def _validate_existing(root: Path, outputs: dict[str, tuple[bytes, int]], symlinks: dict[str, str]) -> None:
    for target, (expected, _mode) in outputs.items():
        path = _check_components(root, target, output=True)
        if path.is_file():
            try:
                current = path.read_bytes()
            except OSError as error:
                raise StageError("Cannot read existing target " + target) from error
            if not _known_existing(target, current, expected):
                raise StageError(
                    "Unknown existing content at "
                    + target
                    + "; refusing to overwrite (sha256 "
                    + _sha256(current)
                    + ")"
                )
    for link_name, link_target in symlinks.items():
        link = _check_components(
            root, link_name, output=False, allow_final_link=True
        )
        if link.is_symlink():
            current = link.readlink()
            if current != Path(link_target) and current.as_posix() != link_target:
                raise StageError("Unexpected symlink target at " + link_name)
        elif link.exists():
            raise StageError("Symlink path is occupied by a non-link at " + link_name)


def _duplicate_boot_service(root: Path) -> str | None:
    rc_dir = _check_components(root, "etc/rc.d", output=False)
    if not os.path.lexists(rc_dir):
        return None
    if rc_dir.is_symlink() or not rc_dir.is_dir():
        raise StageError("NX302J boot service directory is unsafe: etc/rc.d")
    with os.scandir(rc_dir) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            suffix = "e5-boot-ok"
            if entry.name.startswith("S") and entry.name.endswith(suffix):
                digits = entry.name[1:-len(suffix)]
                if digits.isdigit() and entry.name != "S99e5-boot-ok":
                    return "etc/rc.d/" + entry.name
    return None


def _legacy_boot_cleanup_plan(root: Path) -> tuple[list[str], bool]:
    files_to_remove: list[str] = []
    for target, allowed in LEGACY_BOOT_FILES.items():
        path = _check_components(root, target, output=False)
        if not os.path.lexists(path):
            continue
        current = os.lstat(path)
        if not stat.S_ISREG(current.st_mode):
            raise StageError("Unsafe legacy boot file at " + target)
        data = path.read_bytes()
        if _sha256(data) not in allowed and _sha256(_lf(data)) not in allowed:
            raise StageError(
                "Unknown existing legacy boot file at "
                + target
                + "; refusing to remove (sha256 "
                + _sha256(data)
                + ")"
            )
        files_to_remove.append(target)

    link = _check_components(
        root, LEGACY_RC_LINK, output=False, allow_final_link=True
    )
    remove_link = False
    if os.path.lexists(link):
        if not link.is_symlink():
            raise StageError(
                "Legacy boot link path is occupied by a non-link at "
                + LEGACY_RC_LINK
            )
        current = link.readlink()
        if (current != Path(LEGACY_RC_TARGET)
                and current.as_posix() != LEGACY_RC_TARGET):
            raise StageError(
                "Unexpected legacy boot symlink target at " + LEGACY_RC_LINK
            )
        remove_link = True

    duplicate = _duplicate_boot_service(root)
    if duplicate is not None:
        raise StageError("Duplicate auto-default service link at " + duplicate)
    return files_to_remove, remove_link


def _legacy_boot_issues(root: Path) -> list[str]:
    issues: list[str] = []
    for target in (*LEGACY_BOOT_FILES, LEGACY_RC_LINK):
        if os.path.lexists(root.joinpath(*target.split("/"))):
            issues.append("legacy:" + target)
    rc_dir = root / "etc/rc.d"
    if rc_dir.is_dir() and not rc_dir.is_symlink():
        with os.scandir(rc_dir) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                suffix = "e5-boot-ok"
                if entry.name.startswith("S") and entry.name.endswith(suffix):
                    digits = entry.name[1:-len(suffix)]
                    if digits.isdigit() and entry.name != "S99e5-boot-ok":
                        issues.append("duplicate:etc/rc.d/" + entry.name)
    return issues


def _ensure_parent(root: Path, name: str) -> Path:
    relative = _relative(name)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise StageError("Refusing symlink in offline-root path: " + name)
        if current.exists():
            if not current.is_dir():
                raise StageError("Offline-root path is not a directory: " + name)
            continue
        current.mkdir()
        if os.name != "nt":
            os.chmod(current, 0o755)
    return current


def _write_if_changed(root: Path, target: str, data: bytes, mode: int) -> bool:
    path = _check_components(root, target, output=True)
    if path.is_file() and path.read_bytes() == data:
        if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) != mode:
            os.chmod(path, mode)
            return True
        return False
    parent = _ensure_parent(root, target)
    descriptor, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".luci-align.tmp", dir=str(parent)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def stage(root: Path | str) -> dict:
    resolved = _check_root(Path(root))
    outputs, symlinks = build_outputs()
    _validate_existing(resolved, outputs, symlinks)
    legacy_files, legacy_link = _legacy_boot_cleanup_plan(resolved)
    changed: list[str] = []
    for target in sorted(outputs):
        data, mode = outputs[target]
        if _write_if_changed(resolved, target, data, mode):
            changed.append(target)
    for link_name, link_target in sorted(symlinks.items()):
        link = _check_components(
            resolved, link_name, output=False, allow_final_link=True
        )
        if not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(link_target)
            changed.append(link_name)
    for target in legacy_files:
        resolved.joinpath(*target.split("/")).unlink()
        changed.append(target)
    if legacy_link:
        resolved.joinpath(*LEGACY_RC_LINK.split("/")).unlink()
        changed.append(LEGACY_RC_LINK)
    return {
        "root": str(resolved),
        "files": len(outputs),
        "symlinks": len(symlinks),
        "entries": len(outputs) + len(symlinks),
        "changed": tuple(sorted(changed)),
        "preserved_nx_pages": PRESERVED_NX_PAGES,
        "excluded": EXCLUDED_ITEMS,
    }


def check(root: Path | str) -> dict:
    resolved = _check_root(Path(root))
    outputs, symlinks = build_outputs()
    issues: list[str] = []
    for target in sorted(outputs):
        data, mode = outputs[target]
        try:
            path = _check_components(resolved, target, output=True)
        except StageError as error:
            issues.append("unsafe:" + target + ":" + str(error))
            continue
        if not path.is_file():
            issues.append("missing:" + target)
            continue
        if path.read_bytes() != data:
            issues.append("mismatch:" + target)
        elif os.name != "nt" and stat.S_IMODE(path.stat().st_mode) != mode:
            issues.append("mode:" + target)
    for link_name, link_target in sorted(symlinks.items()):
        try:
            link = _check_components(
                resolved, link_name, output=False, allow_final_link=True
            )
        except StageError as error:
            issues.append("unsafe:" + link_name + ":" + str(error))
            continue
        if not link.is_symlink():
            issues.append("missing-link:" + link_name)
        else:
            current = link.readlink()
            if current != Path(link_target) and current.as_posix() != link_target:
                issues.append("link-target:" + link_name)
    issues.extend(_legacy_boot_issues(resolved))
    return {
        "root": str(resolved),
        "files": len(outputs),
        "symlinks": len(symlinks),
        "issues": tuple(issues),
    }


def _tar_bytes(outputs: dict[str, tuple[bytes, int]], symlinks: dict[str, str]) -> bytes:
    raw = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            entries: list[tuple[str, str, object]] = []
            entries.extend((name, "file", (outputs[name][0], outputs[name][1])) for name in outputs)
            entries.extend((name, "link", target) for name, target in symlinks.items())
            for name, kind, payload in sorted(entries, key=lambda item: item[0]):
                info = tarfile.TarInfo(name=name)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                if kind == "file":
                    data, mode = payload
                    info.type = tarfile.REGTYPE
                    info.mode = mode
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                else:
                    info.type = tarfile.SYMTYPE
                    info.mode = 0o777
                    info.linkname = payload
                    info.size = 0
                    archive.addfile(info)
    return raw.getvalue()


def stage_archive(path: Path | str) -> dict:
    destination = Path(path).resolve()
    if destination.exists() and destination.is_dir():
        raise StageError("Archive output path is a directory")
    outputs, symlinks = build_outputs()
    archive_bytes = _tar_bytes(outputs, symlinks)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix="." + destination.name + ".", suffix=".tmp", dir=str(destination.parent)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(archive_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_file(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {
        "archive": str(destination),
        "sha256": _sha256(archive_bytes),
        "bytes": len(archive_bytes),
        "files": len(outputs),
        "symlinks": len(symlinks),
        "entries": len(outputs) + len(symlinks),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--root", type=Path, help="existing offline NX302J root")
    group.add_argument("--archive", type=Path, help="write deterministic tar.gz payload")
    parser.add_argument("--check", action="store_true", help="verify an offline root without writing")
    args = parser.parse_args(argv)
    if args.check and args.root is None:
        parser.error("--check requires --root")
    try:
        if args.archive is not None:
            result = stage_archive(args.archive)
            print(
                "NX302J LuCI alignment archive built: files="
                + str(result["files"])
                + " symlinks="
                + str(result["symlinks"])
                + " sha256="
                + result["sha256"]
            )
            return 0
        if args.check:
            result = check(args.root)
            if result["issues"]:
                print(
                    "NX302J LuCI alignment check failed: issues="
                    + ",".join(result["issues"]),
                    file=sys.stderr,
                )
                return 2
            print(
                "NX302J LuCI alignment check passed: files="
                + str(result["files"])
                + " symlinks="
                + str(result["symlinks"])
            )
            return 0
        result = stage(args.root)
        print(
            "NX302J LuCI alignment staged: files="
            + str(result["files"])
            + " symlinks="
            + str(result["symlinks"])
            + " changed="
            + str(len(result["changed"]))
        )
        return 0
    except (OSError, UnicodeError, StageError, json.JSONDecodeError) as error:
        print("luci-align: " + str(error), file=sys.stderr)
        return 2


# Filled from the pinned outputs and enforced at build time.
FORWARD_OUTPUT_SHA256 = "c17d47afc1e3dadc175d6e546ffe6f9f8807bceb7d4da40200adb3d9dc7ff2e9"
NV_VIEW_SHA256 = "7145ce3efcd6749a016acfe233f0d2e841b16cd2016a4d39df3872564d4d67d4"
EXPECTED_FILE_COUNT = 18

# The 15 view/mu300 files present on the read-only device baseline.
PRESERVED_NX_PAGES = (
    "apn.js",
    "at.js",
    "device.js",
    "euicc.js",
    "home.js",
    "locks.js",
    "settings.js",
    "sim.js",
    "sms.css",
    "sms.js",
    "traffic.js",
)
EXCLUDED_ITEMS = (
    "view/mu300/boot.js: upstream permanent/temporary boot contract replaced by view/nxboot/switch.js",
    "view/mu300/sounds.js: audio path is outside this non-audio staging scope",
    "mu300/buttons.js,nfc.js,product-form.js,wifi-ciphers.js,refresh.js,common.js: NX-owned files not overwritten",
)


if __name__ == "__main__":
    raise SystemExit(main())
