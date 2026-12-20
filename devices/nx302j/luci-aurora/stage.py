#!/usr/bin/env python3
"""Stage the NX302J Aurora 1.4.0 compatibility patch into an offline root.

The offline root must contain the pinned Aurora 1.4.0 base templates and CSS.
The two Aurora JavaScript modules that were missing from the NX302J deployment,
plus the admin toast patch, are copied from this overlay. It does not invoke
hooks, reload services, access the network, or write to a running device.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path


HERE = Path(__file__).resolve().parent
PATCH_TARGET = Path("www/luci-static/aurora/patches/admin.css")
OVERLAY_ROOT = HERE / "root"
PATCH_SOURCE = OVERLAY_ROOT / PATCH_TARGET

AURORA_RELEASE = {
    "version": "1.4.0",
    "url": "https://github.com/eamonxg/luci-theme-aurora/releases/tag/v1.4.0",
    "apk": "luci-theme-aurora-1.4.0-r20260920.apk",
    "apk_sha256": "05f9015e0a4e2859f6a153f69e472f2984481490d4ce6db19b8a41bba7264f1e",
}

UPSTREAM_FILES = {
    "www/luci-static/aurora/main.css": (
        "e05e9834fd1c61e4760b02340c14555cb111a08b577722ffb3a6034cdeca6850"
    ),
    "www/luci-static/resources/menu-aurora.js": (
        "dfaea56baf3161a801d640c44e38e3f250ab5c6b3f37c2f077cbb6249f54b1f4"
    ),
    "www/luci-static/resources/router-aurora.js": (
        "d4500d31a150ea5a7eff9dd9e5a62262942a5debf4b82fbf62ff83ce4d0dd964"
    ),
    "usr/share/ucode/luci/template/themes/aurora/header.ut": (
        "05546e10118b6a0d99c2ee0fe307dc4df19b98b00a005644f98772c9ff98e863"
    ),
    "usr/share/ucode/luci/template/themes/aurora/footer.ut": (
        "05f4a1be8f5ac7ff6bfb63c353116c6296228bfc4bcfc47895c88e154250e6a4"
    ),
}

OVERLAY_FILES = {
    PATCH_TARGET.as_posix(): 0o644,
    "www/luci-static/resources/menu-aurora.js": 0o644,
    "www/luci-static/resources/router-aurora.js": 0o644,
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_root(root: Path) -> dict[str, str]:
    """Verify pinned Aurora files present in an unpacked root.

    The two runtime modules owned by this overlay may be absent from an
    already-deployed NX302J root and are supplied by files(). If they are
    present, they must still match the pinned Aurora 1.4.0 bytes.
    """
    root = Path(root)
    verified: dict[str, str] = {}
    for relative, expected in UPSTREAM_FILES.items():
        path = root / relative
        try:
            data = path.read_bytes()
        except OSError as exc:
            if relative in OVERLAY_FILES:
                continue
            raise ValueError(f"Missing Aurora input: {relative}") from exc
        actual = _sha256(data)
        if actual != expected:
            raise ValueError(
                f"Aurora baseline mismatch for {relative}: "
                f"expected {expected}, found {actual}"
            )
        verified[relative] = actual
    return verified


def files() -> dict[str, tuple[bytes, int]]:
    """Return target path -> (bytes, mode) for the NX302J overlay."""
    items: dict[str, tuple[bytes, int]] = {}
    for relative, mode in OVERLAY_FILES.items():
        source = OVERLAY_ROOT / relative
        try:
            payload = source.read_bytes()
        except OSError as exc:
            raise ValueError(f"Missing overlay source: {relative}") from exc
        if relative == PATCH_TARGET.as_posix():
            payload = payload.replace(b"\r\n", b"\n")
            if b"\r" in payload:
                raise ValueError("Patch source contains a bare carriage return")
        else:
            expected = UPSTREAM_FILES[relative]
            actual = _sha256(payload)
            if actual != expected:
                raise ValueError(
                    f"Overlay source mismatch for {relative}: "
                    f"expected {expected}, found {actual}"
                )
        items[relative] = (payload, mode)
    return items


def _ensure_no_symlinks(root: Path, relative: Path) -> None:
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing symlink in overlay target: {relative}")
    if current.exists() and not current.is_file():
        raise ValueError(f"Overlay target is not a regular file: {relative}")
    parent = current.parent
    if parent.exists() and not parent.is_dir():
        raise ValueError(f"Overlay parent is not a directory: {relative.parent}")


def stage_root(root: Path, *, check: bool = False) -> dict[str, object]:
    """Validate the root and stage the NX302J overlay unless check=True."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"Offline root is not a directory: {root}")
    verified = validate_root(root)
    overlay = files()
    for relative in overlay:
        _ensure_no_symlinks(root, Path(relative))

    targets: dict[str, dict[str, object]] = {}
    for relative, (payload, mode) in overlay.items():
        target = root / relative
        changed = not target.is_file() or target.read_bytes() != payload
        if changed and not check:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".nx302j.tmp")
            try:
                temporary.write_bytes(payload)
                os.chmod(temporary, mode)
                try:
                    os.replace(temporary, target)
                except OSError:
                    if os.name != 'nt':
                        raise
                    target.write_bytes(payload)
            finally:
                if temporary.exists():
                    temporary.unlink()
        targets[relative] = {
            "sha256": _sha256(payload),
            "bytes": len(payload),
            "changed": changed,
            "mode": f"{mode:04o}",
        }

    return {
        "root": str(root),
        "check": check,
        "changed": any(item["changed"] for item in targets.values()),
        "targets": targets,
        "validated": verified,
        "missing_overlay_supplied": sorted(set(UPSTREAM_FILES) - set(verified)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Unpacked offline OpenWrt root")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate and report overlay changes without copying files",
    )
    args = parser.parse_args(argv)
    try:
        result = stage_root(args.root, check=args.check)
    except ValueError as exc:
        parser.exit(2, f"error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
