#!/usr/bin/env python3
"""Audit the released Changxing60 SELinux baseline without touching a device."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
E5 = ROOT / "e5-linux"
CHANGXING = E5 / "devices/changxing60"
MANIFEST = HERE / "fixtures/openwrt-25.12.5-armsr-armv8.manifest"
OPENWRT_MANIFEST_SHA256 = (
    "700277de40df3c675349ca8437685a8c9092acb8599b84a17e0d8036fa074961"
)
OPENWRT_ROOTFS_SHA256 = (
    "493336e176fdc1d6a377763e87a58c5854c24f51e83e586b209783e4bb648d42"
)

ASSIGNMENT = re.compile(r"^(CONFIG_[A-Z0-9_]+)=(.*)$")
UNSET = re.compile(r"^# (CONFIG_[A-Z0-9_]+) is not set$")
SELINUX_TERMS = (
    "selinux",
    "selinuxfs",
    "security.selinux",
    "libselinux",
    "libsepol",
    "policycoreutils",
    "checkpolicy",
    "restorecon",
)
SELINUX_CONFIG_KEYS = (
    "CONFIG_AUDIT",
    "CONFIG_AUDITSYSCALL",
    "CONFIG_SECURITYFS",
    "CONFIG_SECURITY_NETWORK",
    "CONFIG_NETWORK_SECMARK",
    "CONFIG_SECURITY_SELINUX",
    "CONFIG_SECURITY_SELINUX_BOOTPARAM",
    "CONFIG_SECURITY_SELINUX_DEVELOP",
    "CONFIG_SECURITY_SELINUX_AVC_STATS",
    "CONFIG_DEFAULT_SECURITY_SELINUX",
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _config(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in _text(path).splitlines():
        match = ASSIGNMENT.match(line)
        if match:
            values[match.group(1)] = match.group(2)
            continue
        match = UNSET.match(line)
        if match:
            values[match.group(1)] = "n"
    return values


def _enabled_selinux_keys(values: dict[str, str]) -> list[str]:
    enabled = [
        key for key in SELINUX_CONFIG_KEYS
        if values.get(key) == "y"
    ]
    lsm = values.get("CONFIG_LSM", "").strip('"')
    if "selinux" in [token.strip() for token in lsm.split(",")]:
        enabled.append("CONFIG_LSM:selinux")
    return enabled


def _package_names(manifest: str) -> set[str]:
    return {
        line.split(" - ", 1)[0]
        for line in manifest.splitlines()
        if " - " in line and not line.startswith("#")
    }


def _contains_release_selinux_implementation(paths: list[Path]) -> bool:
    for path in paths:
        if path.is_file() and any(
            term in _text(path).casefold() for term in SELINUX_TERMS
        ):
            return True
    return False


def audit() -> dict[str, object]:
    upstream = _config(E5 / "upstream/e5-mainline.config")
    changxing = _config(CHANGXING / "kernel.config")
    nx = _config(E5 / "devices/nx302j/kernel.config")
    manifest = _text(MANIFEST)
    packages = _package_names(manifest)
    selinux_packages = sorted(
        package for package in packages
        if any(term in package.casefold() for term in SELINUX_TERMS)
    )

    release_rootfs_sources = [
        E5 / "openwrt/build-rootfs.sh",
        E5 / "openwrt/build-profile-tf.py",
        E5 / "devices/m8/stage.py",
        E5 / "devices/m8/prepare-root.py",
    ]
    changxing_kernel_sources = [
        CHANGXING / "kernel.config",
        CHANGXING / "prepare-kernel.py",
        CHANGXING / "stage.py",
    ]
    nx_rootfs_sources = [
        E5 / "devices/nx302j/kernel.config",
        E5 / "devices/nx302j/prepare-lts.py",
        E5 / "devices/nx302j/stage.py",
        E5 / "boot/init",
    ]

    release_builder = _text(E5 / "openwrt/build-profile-tf.py")
    generic_boot = _text(E5 / "boot/build-boot-image.py")
    changxing_lsm = changxing.get("CONFIG_LSM", "").strip('"')
    release_feature = bool(
        _enabled_selinux_keys(changxing)
        or "selinux" in [token.strip() for token in changxing_lsm.split(",")]
    )
    release_feature = release_feature or bool(selinux_packages)
    release_feature = release_feature or _contains_release_selinux_implementation(
        release_rootfs_sources + changxing_kernel_sources
    )

    candidates: dict[str, object] = {}
    for name in ("candidate13", "candidate14"):
        path = ROOT / "artifacts/nx-display/native/lts2" / name / "config"
        candidates[name] = {
            "present": path.is_file(),
            "sha256": (
                hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file() else None
            ),
            "enabled_selinux_keys": (
                _enabled_selinux_keys(_config(path)) if path.is_file() else []
            ),
        }

    nx_selinux_implementation = _contains_release_selinux_implementation(
        nx_rootfs_sources
    )
    nx_missing = {
        "kernel_configuration": not bool(_enabled_selinux_keys(nx)),
        "userspace": (
            not bool(selinux_packages)
            and not nx_selinux_implementation
        ),
        "policy_and_boot_hooks": not nx_selinux_implementation,
    }

    return {
        "verdict": "no-upstream-baseline",
        "selinux_is_changxing60_release_feature": release_feature,
        "nx302j_is_ui_only": False,
        "nx302j_missing": nx_missing,
        "upstream": {
            "e5_mainline_config_sha256": hashlib.sha256(
                (E5 / "upstream/e5-mainline.config").read_bytes()
            ).hexdigest(),
            "enabled_selinux_keys": _enabled_selinux_keys(upstream),
        },
        "changxing60": {
            "kernel_config_sha256": hashlib.sha256(
                (CHANGXING / "kernel.config").read_bytes()
            ).hexdigest(),
            "enabled_selinux_keys": _enabled_selinux_keys(changxing),
            "kernel_or_rootfs_implementation_found": (
                _contains_release_selinux_implementation(
                    changxing_kernel_sources + release_rootfs_sources
                )
            ),
        },
        "openwrt_base_rootfs": {
            "manifest": (
                "https://downloads.openwrt.org/releases/25.12.5/"
                "targets/armsr/armv8/openwrt-25.12.5-armsr-armv8.manifest"
            ),
            "manifest_sha256": _sha256_text(manifest),
            "expected_sha256": OPENWRT_MANIFEST_SHA256,
            "archive": (
                "https://downloads.openwrt.org/releases/25.12.5/"
                "targets/armsr/armv8/openwrt-25.12.5-armsr-armv8-rootfs.tar.gz"
            ),
            "archive_expected_sha256": OPENWRT_ROOTFS_SHA256,
            "package_count": len(packages),
            "selinux_packages": selinux_packages,
        },
        "release_boot": {
            "generic_builder_default_mentions_selinux": "selinux=0" in generic_boot,
            "release_builder_passes_explicit_cmdline": "--cmdline" in release_builder,
            "release_builder_asserts_e5_part_v_2": (
                "expected_command" in release_builder
                and "e5.part_v=2" in release_builder
            ),
            "release_builder_mentions_selinux": "selinux" in release_builder.casefold(),
        },
        "nx302j_candidates": candidates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    print(json.dumps(audit(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
