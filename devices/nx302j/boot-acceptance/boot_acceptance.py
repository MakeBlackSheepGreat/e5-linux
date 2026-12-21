#!/usr/bin/env python3
"""NX302J default-OpenWrt and one-shot Android acceptance helper.

Read-only by default.  The only state-changing paths are:

* ``arm`` with ``--execute-arm`` and the exact confirmation token, which calls
  the reviewed boot-compat helper and never writes misc directly;
* ``reboot`` with ``--execute-reboot``, the exact high-risk confirmation token,
  and a freshly verified Wi-Fi or serial backup-management path.

The script never marks Linux successful, never writes ``permanent`` boot state,
never writes a misc page itself, never changes slots, and never retries a
reboot. For ``android-once`` it requires the persistent handoff mirror and
waits through Android ``sys.boot_completed=1`` for the Android-side return
agent to bring up a new OpenWrt boot ID. Observation is limited to a
caller-selected deadline with a hard cap.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, TextIO


HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[3]
SSH_HELPER = PROJECT_ROOT / "tools" / "nx302j-ssh.ps1"
KNOWN_HOSTS = PROJECT_ROOT / "artifacts" / "logs" / "lts3-phone-hostkey"
IDENTITY = Path.home() / ".ssh" / "id_ed25519"

HELPER_PATH = "/usr/libexec/nx-boot-compat/nx-next-boot"
UBUS_STATUS_COMMAND = "ubus call nxboot status '{}'"
PERSISTENT_ONCE_PATH = "/etc/e5linux/android-once"
GUARD_HEALTH_MAGIC = "NX302J_SCREEN_RECOVERY_HEALTH_OK_V1"
RETURN_AGENT_MODULE = "/data/adb/modules/nx302j_boot_return"
RETURN_AGENT_STATE = "/data/adb/nx302j-boot-return"

LINUX_TRIAL_HEX = (
    "5f61000042434142010200002f001e000000000000000000000000001c4994eb"
)
LINUX_CONSUMED_HEX = (
    "5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a"
)
ANDROID_TEMPLATE_HEX = (
    "5f62000042434142010200001e009f0000000000000000000000000039be0c19"
)
ANDROID_CONSUMED_HEX = (
    "5f62000042434142010200001e008f000000000000000000000000005582be7f"
)
ANDROID_LEGACY_HEX = (
    "5f62000042434142010200009e009f00000000000000000000000000cd53f145"
)
ANDROID_POSTBOOT_HEXES = {
    ANDROID_TEMPLATE_HEX,
    ANDROID_CONSUMED_HEX,
    ANDROID_LEGACY_HEX,
}

EXPECTED_BOOT_B_PREFIX48_SHA256 = (
    "60340ff170c3379bfd23d93efe140e9057fe149097f686d915a5897ceff403ea"
)
EXPECTED_BOOT_A_PREFIX48_SHA256 = (
    "c8c6eb2d57d94145ca92aa9039aca6bc59c6deb8d873bc023925dd503c7a08cd"
)

EXPECTED_DEPLOYED_FILES: dict[str, tuple[str, str]] = {
    "/usr/libexec/nx-boot-compat/nx-next-boot": (
        "sha256",
        "cb53eb10cfe3191fda5d5c486847a2797c2e9e22ee7d5ec2c189ba2a98107e67",
    ),
    "/usr/libexec/nx-boot-compat/nxboot.uc": (
        "sha256",
        "0064eb431ee05b1af5626810d4523d195f175b23666d74c9326c4446ae621127",
    ),
    "/usr/libexec/unisoc-boot-default": (
        "sha256",
        "91cf875b5cd7f7cffb9a2e67b839bd6f0e9407fc0cfed8248328f947c63e03e8",
    ),
    "/usr/share/ucode/unisoc/boot-default.uc": (
        "sha256",
        "f35469b18bd9e60c05c3c66018177fca66b86f4d956903f8932c86b70461b339",
    ),
    "/usr/libexec/unisoc-modem/boot-temporary.uc": (
        "sha256",
        "2a186dc683a0e164573c2590546062de60b901ac4044ff35166637eb9a16a6b0",
    ),
    "/etc/init.d/e5-boot-ok": (
        "sha256",
        "f02ea34d1d37d0080743cf3ec658157cee664bef7c9fe0ed84147efd099f5e0f",
    ),
    "/usr/libexec/rpcd/nxboot": (
        "sha256",
        "c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432",
    ),
    "/usr/share/luci/menu.d/luci-app-nxboot.json": (
        "sha256",
        "28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e",
    ),
    "/usr/share/rpcd/acl.d/luci-app-nxboot.json": (
        "sha256",
        "e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5",
    ),
    "/www/luci-static/resources/view/nxboot/switch.js": (
        "sha256",
        "7c84d28ce7f5b6ebce20ba857b192c77a7f33e5be3d1a761b2d356695bba8353",
    ),
    "/usr/libexec/nx-boot-compat/nx-trial-guard": (
        "sha256",
        "219665c66834a7b394a69f4e83433a6d7862399fe24639a806134693de8e17ac",
    ),
    "/etc/init.d/nx-trial-guard": (
        "sha256",
        "f7fd76f8127dfb8a1de8144c2f976082bf436b055edda11d419655a8a5e74644",
    ),
    "/usr/libexec/nx-boot-compat/nx-handoff-sync": (
        "sha256",
        "c94f286c44d2eab4ed66a0562b5c75bb7c17763bb0a707f0cd6f8eabc3731a05",
    ),
    "/etc/init.d/nx-handoff-sync": (
        "sha256",
        "3de005c59554ccd31fb73cfc098c9ada0c7f30e2ccd99c25fd472392f4190743",
    ),
    "/usr/share/nx302j/android-return/module.prop": (
        "sha256",
        "1c2056c205601ffc705c58501639b7ab193a8c03085d2a1358bd7f6431994c4b",
    ),
    "/usr/share/nx302j/android-return/customize.sh": (
        "sha256",
        "65ee03ef186872cdabda2f232a2bd649a0632380ea04a34ed0af05fa733b2e1a",
    ),
    "/usr/share/nx302j/android-return/service.sh": (
        "sha256",
        "5a3125651db44176b2b07da45dc1abe0b595ca830d50b35a6ab3239824e3c351",
    ),
    "/usr/share/nx302j/android-return/nx-android-return.sh": (
        "sha256",
        "4bf7fff1e31593f7a3778d9ca67087d6e39beb095ee2315b1146217e11871018",
    ),
    "/etc/rc.d/S99e5-boot-ok": ("link", "../init.d/e5-boot-ok"),
    "/etc/rc.d/S20nx-trial-guard": ("link", "../init.d/nx-trial-guard"),
    "/etc/rc.d/S21nx-handoff-sync": ("link", "../init.d/nx-handoff-sync"),
}

RESCUE_EXPECTED = {
    "assets/tools/spd-dump-v220/spd_dump_full.exe": (
        14408704,
        "7ddd36cd80343702b688d4a917ebafca12052b5e5ebbf128b8093b648649aed7",
    ),
    "assets/tools/spd-dump-v220/fdl1-dl.bin": (
        62024,
        "4bebf3d2f19610023cadd2c536e8c22911ba942dcfa10dc1ac2bd317e349cd07",
    ),
    "assets/tools/spd-dump-v220/fdl2-dl.bin": (
        1035432,
        "95fd4ecaeaf0d7d762c45be37771a58b2bc7a59339fbd76293c09d04378eeb61",
    ),
    "artifacts/misc/misc-restore-4k.bin": (
        4096,
        "1d3d144e43fb1011469f88264a2a9ed294dbf36b13efbc2938791e8eb5be94a4",
    ),
    "tools/rescue-fix.ps1": (
        8086,
        "879cdbf9cfe95cbd50870e559ce8f4c35015d04d08a137d8de34bc707539047e",
    ),
}

BACKUP_DIR = PROJECT_ROOT / "backup" / "nx-c13v3-session6-1217"
EXPECTED_BACKUP_MISC = (
    4096,
    "1d3d144e43fb1011469f88264a2a9ed294dbf36b13efbc2938791e8eb5be94a4",
)
EXPECTED_BACKUP_GPT = (
    32768,
    "2de79658e1db7dec6f3521d68ffe6a00d8954159c77d1f192a881124b5cb25a7",
)

ARM_CONFIRMATION = "ARM_NX302J_BOOT_ACCEPTANCE"
REBOOT_CONFIRMATION = "REBOOT_NX302J_BOOT_ACCEPTANCE"
DEFAULT_OBSERVE_SECONDS = 180
MAX_OBSERVE_SECONDS = 300
DEFAULT_POLL_SECONDS = 5.0

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


class SafetyRefusal(RuntimeError):
    """A mutation gate was not satisfied."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def file_sha256(path: Path, *, limit: int | None = None) -> str:
    digest = hashlib.sha256()
    remaining = limit
    with path.open("rb") as stream:
        while True:
            size = 1024 * 1024 if remaining is None else min(1024 * 1024, remaining)
            if size <= 0:
                break
            chunk = stream.read(size)
            if not chunk:
                break
            digest.update(chunk)
            if remaining is not None:
                remaining -= len(chunk)
    return digest.hexdigest()


def decode_control(hex_value: str | None) -> dict[str, Any] | None:
    if not isinstance(hex_value, str):
        return None
    cleaned = re.sub(r"\s+", "", hex_value).lower()
    if len(cleaned) != 64 or re.fullmatch(r"[0-9a-f]{64}", cleaned) is None:
        return None
    raw = bytes.fromhex(cleaned)
    stored_crc = struct.unpack_from("<I", raw, 28)[0]
    computed_crc = zlib.crc32(raw[:28]) & 0xFFFFFFFF
    slot_a = raw[12]
    slot_b = raw[14]
    return {
        "hex": cleaned,
        "suffix": raw[:4].decode("ascii", "replace").rstrip("\x00"),
        "magic": raw[4:8].decode("ascii", "replace"),
        "version": raw[8],
        "slot_count": raw[9] & 0x07,
        "stored_crc32": f"{stored_crc:08x}",
        "computed_crc32": f"{computed_crc:08x}",
        "crc_ok": stored_crc == computed_crc,
        "a": {
            "raw_hex": f"{slot_a:02x}",
            "successful": bool(slot_a & 0x80),
            "tries": (slot_a >> 4) & 0x07,
            "priority": slot_a & 0x0F,
        },
        "b": {
            "raw_hex": f"{slot_b:02x}",
            "successful": bool(slot_b & 0x80),
            "tries": (slot_b >> 4) & 0x07,
            "priority": slot_b & 0x0F,
        },
    }


def parse_remote_sections(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        match = re.fullmatch(r"@@([A-Za-z0-9_]+)@@", line.strip())
        if match:
            current = match.group(1).lower()
            sections[current] = []
            continue
        if current is not None:
            sections[current].append(line.rstrip("\r"))
    return {
        key: "\n".join(lines).strip("\r\n")
        for key, lines in sections.items()
    }


def parse_json_section(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    candidate = text.strip()
    if not candidate.startswith("{"):
        start = candidate.find("{")
        if start < 0:
            return None
        candidate = candidate[start:]
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _remote_script(full: bool) -> str:
    boot_hash_lines = ""
    if full:
        boot_hash_lines = r"""
say control_page_sha256
dd if="${misc}" bs=4096 count=1 2>/dev/null | sha256sum 2>&1
say control_hex
dd if="${misc}" bs=4096 count=1 2>/dev/null | od -An -v -tx1 -j 2048 -N 32 2>/dev/null | tr -d ' \n\r'
printf '\n'
say boot_a_prefix48_sha256
dd if=/dev/block/by-name/boot_a bs=4096 count=12288 2>/dev/null | sha256sum 2>&1
say boot_b_prefix48_sha256
dd if=/dev/block/by-name/boot_b bs=4096 count=12288 2>/dev/null | sha256sum 2>&1
say boot_files
for p in \
  /usr/libexec/nx-boot-compat/nx-next-boot \
  /usr/libexec/nx-boot-compat/nx-trial-guard \
  /usr/libexec/nx-boot-compat/nx-handoff-sync \
  /usr/libexec/nx-boot-compat/nxboot.uc \
  /usr/libexec/unisoc-boot-default \
  /usr/share/ucode/unisoc/boot-default.uc \
  /usr/libexec/unisoc-modem/boot-temporary.uc \
  /usr/libexec/rpcd/nxboot \
  /usr/share/luci/menu.d/luci-app-nxboot.json \
  /usr/share/rpcd/acl.d/luci-app-nxboot.json \
  /www/luci-static/resources/view/nxboot/switch.js \
  /etc/init.d/e5-boot-ok \
  /etc/init.d/nx-trial-guard \
  /etc/init.d/nx-handoff-sync \
  /etc/rc.d/S99e5-boot-ok \
  /etc/rc.d/S20nx-trial-guard \
  /etc/rc.d/S21nx-handoff-sync \
  /usr/share/nx302j/android-return/module.prop \
  /usr/share/nx302j/android-return/customize.sh \
  /usr/share/nx302j/android-return/service.sh \
  /usr/share/nx302j/android-return/nx-android-return.sh; do
  if [ -L "$p" ]; then
    printf 'LINK %s -> %s\n' "$p" "$(readlink "$p" 2>/dev/null)"
  elif [ -e "$p" ]; then
    sha256sum "$p" 2>&1
  else
    printf 'MISSING %s\n' "$p"
  fi
done
"""
    return (
        r"""
set +e
say() { printf '\n@@%s@@\n' "$1"; }
say uname
uname -a 2>&1
say boot_id
cat /proc/sys/kernel/random/boot_id 2>&1
say uptime
cat /proc/uptime 2>&1
say cmdline
cat /proc/cmdline 2>&1
say openwrt_release
cat /etc/openwrt_release 2>&1
say ubus_list
ubus list nxboot 2>&1
say ubus_status
ubus call nxboot status '{}' 2>&1
say helper_status
/usr/libexec/nx-boot-compat/nx-next-boot status --json 2>&1
say intent
cat /etc/e5linux/default-boot 2>&1
say slot_file
cat /etc/e5/linux-slot 2>&1
say misc_dev
cat /run/e5linux/misc-dev 2>&1
say links
readlink /dev/block/by-name/misc 2>&1
readlink /dev/block/by-name/boot_a 2>&1
readlink /dev/block/by-name/boot_b 2>&1
misc=$(sed -n '1p' /run/e5linux/misc-dev 2>/dev/null | tr -d '\r\n')
case "$misc" in
  /dev/[A-Za-z0-9._/-]*) ;;
  *) misc=/dev/block/by-name/misc ;;
esac
"""
        + boot_hash_lines
        + r"""
say runtime
for p in \
  /run/stay \
  /run/.trial-guard \
  /run/.trial-guard/run \
  /run/.trial-guard/ready \
  /run/.trial-guard/deadline \
  /run/.trial-guard/health-ok \
  /run/.trial-guard/healthy \
  /run/.trial-guard/cancelled \
  /run/.trial-guard/boot-id \
  /run/e5linux/android-once \
  /etc/e5linux/android-once \
  /run/openwrt-boot-manual; do
  if [ -L "$p" ]; then
    printf 'SYMLINK %s\n' "$p"
  elif [ -d "$p" ]; then
    printf 'DIR %s\n' "$p"
  elif [ -f "$p" ]; then
    printf 'FILE %s\n' "$p"
  else
    printf 'MISSING %s\n' "$p"
  fi
done
say trial_guard_run
sed -n '1,80p' /run/.trial-guard/run 2>&1
say health_marker
sed -n '1,4p' /run/.trial-guard/health-ok 2>&1
say guard_boot_id
sed -n '1,4p' /run/.trial-guard/boot-id 2>&1
say once_marker
if [ -f /run/e5linux/android-once ]; then
  wc -c /run/e5linux/android-once 2>&1
  sed -n '1,12p' /run/e5linux/android-once 2>&1
else
  printf 'MISSING\n'
fi
say persistent_once_marker
if [ ! -L /etc/e5linux/android-once ] && [ -f /etc/e5linux/android-once ]; then
  sed -n '1,8p' /etc/e5linux/android-once 2>&1
else
  printf 'MISSING\n'
fi
say guard_cancelled
sed -n '1,8p' /run/.trial-guard/cancelled 2>&1
say guard_healthy
sed -n '1,2p' /run/.trial-guard/healthy 2>&1
say guard_processes
for p in /proc/[0-9]*; do
  pid=${p##*/}
  [ "$pid" = "$$" ] && continue
  c=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
  case "$c" in
    *.trial-guard/busybox*|*unisoc-boot-default*|*.trial-guard/run*|*nx-trial-guard*)
      printf '%s %s\n' "$pid" "$c"
      ;;
  esac
done
say handoff_sync_processes
for p in /proc/[0-9]*; do
  pid=${p##*/}
  [ "$pid" = "$$" ] && continue
  c=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
  case "$c" in
    *nx-handoff-sync*) printf '%s %s\n' "$pid" "$c" ;;
  esac
done
say ipv4
ip -4 addr show 2>&1
say iw_dev
iw dev 2>&1
say udc_state
cat /sys/class/udc/25100000.dwc3/state 2>&1
say console_tty
cat /sys/class/tty/console/active 2>&1
say reboot_path
command -v reboot 2>&1
exit 0
"""
    )


def parse_remote_snapshot(text: str) -> dict[str, Any]:
    sections = parse_remote_sections(text)
    ubus_status = parse_json_section(sections.get("ubus_status"))
    helper_status = parse_json_section(sections.get("helper_status"))

    files: dict[str, dict[str, Any]] = {}
    for line in sections.get("boot_files", "").splitlines():
        line = line.strip()
        if not line:
            continue
        link = re.match(r"^LINK\s+(\S+)\s+->\s+(.+)$", line)
        missing = re.match(r"^MISSING\s+(\S+)$", line)
        digest = re.match(r"^([0-9a-f]{64})\s+(\S+)$", line)
        if link:
            files[link.group(1)] = {"kind": "link", "value": link.group(2)}
        elif missing:
            files[missing.group(1)] = {"kind": "missing", "value": None}
        elif digest:
            files[digest.group(2)] = {"kind": "sha256", "value": digest.group(1)}

    runtime: dict[str, str] = {}
    for line in sections.get("runtime", "").splitlines():
        match = re.match(r"^(FILE|DIR|MISSING|SYMLINK)\s+(\S+)$", line.strip())
        if match:
            runtime[match.group(2)] = match.group(1)

    links = sections.get("links", "").splitlines()
    while len(links) < 3:
        links.append("")
    boot_id_match = UUID_RE.search(sections.get("boot_id", ""))
    uptime_parts = sections.get("uptime", "").split()
    try:
        uptime = float(uptime_parts[0]) if uptime_parts else None
    except ValueError:
        uptime = None
    once_marker = sections.get("once_marker", "")

    return {
        "reachable": True,
        "error": None,
        "uname": sections.get("uname", ""),
        "boot_id": boot_id_match.group(0).lower() if boot_id_match else None,
        "uptime_seconds": uptime,
        "cmdline": sections.get("cmdline", ""),
        "openwrt_release": sections.get("openwrt_release", ""),
        "ubus_list": sections.get("ubus_list", ""),
        "ubus_nxboot": ubus_status,
        "helper_status": helper_status,
        "intent": sections.get("intent", "").strip(),
        "slot_file": sections.get("slot_file", "").strip(),
        "misc_dev": sections.get("misc_dev", "").strip(),
        "misc_link": links[0].strip(),
        "boot_a_link": links[1].strip(),
        "boot_b_link": links[2].strip(),
        "control_page_sha256": sections.get("control_page_sha256", "").split()[0].lower()
        if sections.get("control_page_sha256", "").split()
        else None,
        "control_hex": re.sub(r"\s+", "", sections.get("control_hex", "")).lower() or None,
        "boot_a_prefix48_sha256": sections.get("boot_a_prefix48_sha256", "").split()[0].lower()
        if sections.get("boot_a_prefix48_sha256", "").split()
        else None,
        "boot_b_prefix48_sha256": sections.get("boot_b_prefix48_sha256", "").split()[0].lower()
        if sections.get("boot_b_prefix48_sha256", "").split()
        else None,
        "files": files,
        "runtime": runtime,
        "trial_guard_run": sections.get("trial_guard_run", ""),
        "health_marker": sections.get("health_marker", "").strip(),
        "guard_boot_id": sections.get("guard_boot_id", "").strip(),
        "once_marker": once_marker,
        "persistent_once_marker": sections.get("persistent_once_marker", "").strip(),
        "guard_cancelled": sections.get("guard_cancelled", "").strip(),
        "guard_healthy": sections.get("guard_healthy", "").strip(),
        "guard_processes": [
            line.strip()
            for line in sections.get("guard_processes", "").splitlines()
            if line.strip()
        ],
        "handoff_sync_processes": [
            line.strip()
            for line in sections.get("handoff_sync_processes", "").splitlines()
            if line.strip()
        ],
        "ipv4": sections.get("ipv4", ""),
        "iw_dev": sections.get("iw_dev", ""),
        "udc_state": sections.get("udc_state", "").strip(),
        "console_tty": sections.get("console_tty", "").strip(),
        "reboot_path": sections.get("reboot_path", "").strip(),
    }


def unreachable_snapshot(error: str) -> dict[str, Any]:
    return {
        "reachable": False,
        "error": error,
        "boot_id": None,
    }


class RealBackend:
    """Host and SSH operations used by the CLI."""

    def __init__(self) -> None:
        self._adb_port: int | None = None

    def _adb_env(self) -> dict[str, str]:
        if self._adb_port is None:
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.bind(("127.0.0.1", 0))
                self._adb_port = int(probe.getsockname()[1])
            finally:
                probe.close()
        environment = os.environ.copy()
        environment["ANDROID_ADB_SERVER_PORT"] = str(self._adb_port)
        return environment

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    def _powershell(self) -> str:
        return shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"

    def _run_ssh(
        self,
        remote_command: str,
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [
            self._powershell(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SSH_HELPER),
            "-RemoteCommand",
            remote_command,
        ]
        return subprocess.run(
            command,
            cwd=str(cwd or PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, timeout),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def remote_full(self, *, timeout: float = 75) -> dict[str, Any]:
        try:
            result = self._run_ssh(_remote_script(full=True), timeout=timeout)
        except Exception as exc:  # pragma: no cover - host failure path
            return unreachable_snapshot(f"ssh helper failed: {exc}")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            return unreachable_snapshot(f"ssh helper exit {result.returncode}: {detail[-500:]}")
        snapshot = parse_remote_snapshot(result.stdout)
        if not snapshot.get("boot_id"):
            return unreachable_snapshot("primary SSH reply did not contain a boot ID")
        return snapshot

    def remote_light(self, *, timeout: float = 15) -> dict[str, Any]:
        try:
            result = self._run_ssh(_remote_script(full=False), timeout=timeout)
        except Exception as exc:
            return unreachable_snapshot(f"ssh helper failed: {exc}")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            return unreachable_snapshot(f"ssh helper exit {result.returncode}: {detail[-300:]}")
        snapshot = parse_remote_snapshot(result.stdout)
        if not snapshot.get("boot_id"):
            return unreachable_snapshot("primary SSH reply did not contain a boot ID")
        return snapshot

    def run_remote_helper(self, action: str) -> dict[str, Any]:
        commands = {
            "default-openwrt": f"{HELPER_PATH} default-openwrt",
            "android-once": f"{HELPER_PATH} android-once",
        }
        if action not in commands:
            raise SafetyRefusal(f"unsupported helper action: {action}")
        result = self._run_ssh(commands[action], timeout=30)
        return {
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
        }

    def query_helper_status(self) -> dict[str, Any]:
        result = self._run_ssh(f"{HELPER_PATH} status --json", timeout=20)
        payload = parse_json_section(result.stdout)
        return {
            "returncode": result.returncode,
            "payload": payload,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
        }

    def send_reboot(self) -> dict[str, Any]:
        try:
            result = self._run_ssh("sync; reboot", timeout=15)
            return {
                "attempted": True,
                "returncode": result.returncode,
                "stdout": result.stdout.strip(),
                "stderr": result.stderr.strip(),
            }
        except subprocess.TimeoutExpired:
            return {
                "attempted": True,
                "returncode": None,
                "stdout": "",
                "stderr": "SSH transport timed out after reboot request",
            }
        except Exception as exc:
            return {
                "attempted": False,
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
            }

    def host_inventory(self) -> dict[str, Any]:
        script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$brom = @(Get-PnpDevice | Where-Object { $_.InstanceId -match 'VID_1782&PID_4D00' } | ForEach-Object {
  [pscustomobject]@{ Status=$_.Status; Problem=$_.Problem; FriendlyName=$_.FriendlyName; InstanceId=$_.InstanceId }
})
$serialDevices = @(Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match '\(COM\d+\)' } | ForEach-Object {
  [pscustomobject]@{ Name=$_.Name; DeviceID=$_.DeviceID; Status=$_.Status }
})
$net = @()
foreach ($ip in @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' })) {
  $adapter = Get-NetAdapter -InterfaceIndex $ip.InterfaceIndex
  $net += [pscustomobject]@{
    InterfaceAlias=$ip.InterfaceAlias
    IPAddress=$ip.IPAddress
    PrefixLength=$ip.PrefixLength
    AddressState=$ip.AddressState
    AdapterStatus=$adapter.Status
    Description=$adapter.InterfaceDescription
  }
}
$elevated = (New-Object Security.Principal.WindowsPrincipal(
  [Security.Principal.WindowsIdentity]::GetCurrent()
)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$processes = @(Get-Process spd_dump,spd_dump_full | ForEach-Object {
  [pscustomobject]@{ Name=$_.ProcessName; Id=$_.Id }
})
[pscustomobject]@{
  Elevated=$elevated
  BromDevices=$brom
  SerialPorts=@([System.IO.Ports.SerialPort]::GetPortNames())
  SerialDevices=$serialDevices
  Network=$net
  SpdProcesses=$processes
} | ConvertTo-Json -Depth 6 -Compress
"""
        try:
            result = subprocess.run(
                [self._powershell(), "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode != 0:
                return {"error": f"host inventory exit {result.returncode}"}
            value = json.loads(result.stdout.strip() or "{}")
            return value if isinstance(value, dict) else {"error": "inventory not object"}
        except Exception as exc:  # pragma: no cover - host failure path
            return {"error": str(exc)}

    def _run_wifi_ssh(
        self,
        source_ip: str,
        remote_command: str,
        *,
        timeout: float,
        device_ip: str = "192.168.77.1",
    ) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
        ssh = shutil.which("ssh")
        if not ssh or not IDENTITY.is_file() or not KNOWN_HOSTS.is_file():
            return None, "ssh, identity, or dedicated known-hosts file unavailable"
        command = [
            ssh,
            "-F",
            "none",
            "-b",
            source_ip,
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-i",
            str(IDENTITY),
            "-o",
            "ConnectTimeout=6",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "GlobalKnownHostsFile=none",
            "-o",
            f"UserKnownHostsFile={KNOWN_HOSTS}",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "KexAlgorithms=curve25519-sha256",
            "-o",
            "HostKeyAlgorithms=ssh-ed25519",
            f"root@{device_ip}",
            remote_command,
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(1.0, timeout),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            return None, str(exc)
        return result, None

    def probe_wifi(self, source_ip: str, device_ip: str = "192.168.77.1") -> dict[str, Any]:
        result, error = self._run_wifi_ssh(
            source_ip,
            "printf 'WIFI_BACKUP_OK '; cat /proc/sys/kernel/random/boot_id",
            timeout=12,
            device_ip=device_ip,
        )
        if result is None:
            return {"ok": False, "source_ip": source_ip, "error": error}
        match = UUID_RE.search(result.stdout)
        boot_id = match.group(0).lower() if match else None
        ok = result.returncode == 0 and "WIFI_BACKUP_OK" in result.stdout and boot_id is not None
        return {
            "ok": ok,
            "source_ip": source_ip,
            "device_ip": device_ip,
            "boot_id": boot_id,
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip()[-500:],
        }

    def wifi_snapshot(
        self,
        source_ip: str,
        *,
        timeout: float = 60,
        device_ip: str = "192.168.77.1",
    ) -> dict[str, Any]:
        result, error = self._run_wifi_ssh(
            source_ip,
            _remote_script(full=True),
            timeout=timeout,
            device_ip=device_ip,
        )
        if result is None:
            snapshot = unreachable_snapshot(f"wifi backup probe failed: {error}")
            snapshot["observed_via"] = "wifi_backup"
            return snapshot
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            snapshot = unreachable_snapshot(
                f"wifi backup ssh exit {result.returncode}: {detail[-500:]}"
            )
            snapshot["observed_via"] = "wifi_backup"
            return snapshot
        snapshot = parse_remote_snapshot(result.stdout)
        snapshot["observed_via"] = "wifi_backup"
        if not snapshot.get("boot_id"):
            snapshot["reachable"] = False
            snapshot["error"] = "wifi backup SSH reply did not contain a boot ID"
        return snapshot

    def probe_serial(self, port: str) -> dict[str, Any]:
        try:
            import serial  # type: ignore
        except Exception as exc:
            return {"ok": False, "port": port, "error": f"pyserial unavailable: {exc}"}
        nonce = uuid.uuid4().hex[:12]
        token = f"NX302J_SERIAL_BACKUP_OK_{nonce}"
        command = (
            f"printf '{token} '; cat /proc/sys/kernel/random/boot_id\r"
        )
        response = ""
        error = None
        try:
            with serial.Serial(port, 115200, timeout=0.2, write_timeout=0.5) as stream:
                stream.reset_input_buffer()
                stream.write(b"\r")
                stream.flush()
                time.sleep(0.2)
                stream.reset_input_buffer()
                stream.write(command.encode("ascii"))
                stream.flush()
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    chunk = stream.read(512)
                    if chunk:
                        response += chunk.decode("utf-8", "replace")
                        if token in response and UUID_RE.search(response):
                            break
        except Exception as exc:
            error = str(exc)
        boot_id_match = UUID_RE.search(response)
        boot_id = boot_id_match.group(0).lower() if boot_id_match else None
        ok = error is None and token in response and boot_id is not None
        return {
            "ok": ok,
            "port": port,
            "boot_id": boot_id,
            "nonce": nonce,
            "response_tail": response[-500:],
            "error": error,
        }

    def adb_list(self, *, timeout: float = 8) -> list[dict[str, str]]:
        adb = shutil.which("adb")
        if not adb:
            return []
        try:
            result = subprocess.run(
                [adb, "devices", "-l"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(1.0, timeout),
                env=self._adb_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            return []
        entries: list[dict[str, str]] = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                entries.append({"serial": parts[0], "state": parts[1], "detail": line})
        return entries

    def _adb_text(self, adb: str, serial: str, args: list[str], timeout: float = 8) -> str:
        try:
            result = subprocess.run(
                [adb, "-s", serial, *args],
                capture_output=True,
                timeout=timeout,
                env=self._adb_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.stdout.decode("utf-8", "replace").strip()
        except Exception:
            return ""

    def adb_snapshot(self, serial: str, *, timeout: float = 12) -> dict[str, Any]:
        adb = shutil.which("adb")
        if not adb:
            return {"serial": serial, "available": False, "error": "adb missing"}
        slot_suffix = self._adb_text(
            adb, serial, ["shell", "getprop", "ro.boot.slot_suffix"], timeout
        )
        model = self._adb_text(adb, serial, ["shell", "getprop", "ro.product.model"], timeout)
        build = self._adb_text(
            adb, serial, ["shell", "getprop", "ro.build.display.id"], timeout
        )
        boot_id = self._adb_text(
            adb,
            serial,
            ["shell", "cat", "/proc/sys/kernel/random/boot_id"],
            timeout,
        )
        control_hex = None
        control_error = None
        boot_completed = self._adb_text(
            adb, serial, ["shell", "getprop", "sys.boot_completed"], timeout
        )
        try:
            raw_result = subprocess.run(
                [
                    adb,
                    "-s",
                    serial,
                    "exec-out",
                    "su",
                    "-c",
                    "dd if=/dev/block/by-name/misc bs=4096 count=1 2>/dev/null",
                ],
                capture_output=True,
                timeout=max(2.0, timeout),
                env=self._adb_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            raw = raw_result.stdout
            if raw_result.returncode == 0 and len(raw) == 4096:
                control_hex = raw[0x800:0x820].hex()
            else:
                control_error = (
                    f"read-only misc page unavailable: rc={raw_result.returncode} bytes={len(raw)}"
                )
        except Exception as exc:
            control_error = str(exc)
        installed = self._adb_text(
            adb,
            serial,
            [
                "shell",
                "su -c " + shlex.quote(
                    f'test -f {RETURN_AGENT_MODULE}/module.prop && '
                    f'test -x {RETURN_AGENT_MODULE}/nx-android-return.sh && '
                    'echo installed || echo missing'
                ),
            ],
            timeout,
        )
        consumed = self._adb_text(
            adb,
            serial,
            [
                "shell",
                "su -c " + shlex.quote(f"cat {RETURN_AGENT_STATE}/consumed 2>/dev/null"),
            ],
            timeout,
        ).strip()
        last_result = self._adb_text(
            adb,
            serial,
            [
                "shell",
                "su -c " + shlex.quote(f"cat {RETURN_AGENT_STATE}/last-result 2>/dev/null"),
            ],
            timeout,
        ).strip()
        agent_version = self._adb_text(
            adb,
            serial,
            [
                "shell",
                "su -c " + shlex.quote(
                    f"sed -n 's/^version=//p' {RETURN_AGENT_MODULE}/module.prop 2>/dev/null"
                ),
            ],
            timeout,
        ).strip()
        id_match = UUID_RE.search(boot_id)
        return {
            "serial": serial,
            "available": True,
            "slot_suffix": slot_suffix,
            "model": model,
            "build": build,
            "boot_id": id_match.group(0).lower() if id_match else None,
            "boot_completed": boot_completed.strip(),
            "control_hex": control_hex,
            "control_error": control_error,
            "return_agent": {
                "installed": installed.strip() == "installed",
                "version": agent_version or None,
                "consumed_request_id": consumed or None,
                "last_result": last_result or None,
            },
        }

    def adb_stop(self) -> None:
        adb = shutil.which("adb")
        if not adb or self._adb_port is None:
            return
        environment = self._adb_env()
        try:
            subprocess.run(
                [adb, "kill-server"],
                capture_output=True,
                timeout=8,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
        finally:
            self._adb_port = None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def discover_wifi_source_ips(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    excluded = re.compile(r"usb|ncm|tailscale|hyper-v|bluetooth|virtual", re.IGNORECASE)
    wifi_name = re.compile(r"wi[- ]?fi|wireless|wlan|802\.11", re.IGNORECASE)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in _as_list(inventory.get("Network")):
        if not isinstance(row, dict):
            continue
        ip = str(row.get("IPAddress") or "")
        description = str(row.get("Description") or "")
        alias = str(row.get("InterfaceAlias") or "")
        status = str(row.get("AdapterStatus") or "")
        if not ip or ip.startswith("169.254.") or ip == "192.168.77.200":
            continue
        if status.lower() != "up":
            continue
        if excluded.search(description) or excluded.search(alias):
            continue
        if not wifi_name.search(description) and not wifi_name.search(alias):
            continue
        if ip in seen:
            continue
        seen.add(ip)
        candidates.append(
            {
                "ip": ip,
                "alias": alias,
                "description": description,
                "status": status,
            }
        )
    return candidates


def discover_usb_serial_ports(inventory: dict[str, Any]) -> list[str]:
    ports: list[str] = []
    for row in _as_list(inventory.get("SerialDevices")):
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "")
        device_id = str(row.get("DeviceID") or "")
        status = str(row.get("Status") or "")
        if status and status.upper() != "OK":
            continue
        if "USB" not in device_id.upper() and not name.upper().startswith("USB"):
            continue
        if "BTHENUM" in device_id.upper():
            continue
        match = re.search(r"(COM\d+)", name, re.IGNORECASE)
        if match and match.group(1).upper() not in ports:
            ports.append(match.group(1).upper())
    return ports


def evaluate_rescue(inventory: dict[str, Any]) -> dict[str, Any]:
    assets: dict[str, Any] = {}
    for relative, (expected_size, expected_hash) in RESCUE_EXPECTED.items():
        path = PROJECT_ROOT / relative
        if not path.is_file():
            assets[relative] = {"ok": False, "error": "missing"}
            continue
        size = path.stat().st_size
        digest = file_sha256(path)
        assets[relative] = {
            "ok": size == expected_size and digest == expected_hash,
            "size": size,
            "expected_size": expected_size,
            "sha256": digest,
            "expected_sha256": expected_hash,
        }

    page = PROJECT_ROOT / "artifacts" / "misc" / "misc-restore-4k.bin"
    page_control = None
    page_first32_zero = False
    if page.is_file():
        raw = page.read_bytes()
        page_control = raw[0x800:0x820].hex() if len(raw) == 4096 else None
        page_first32_zero = len(raw) == 4096 and raw[:32] == b"\x00" * 32
    restore_page_valid = (
        assets.get("artifacts/misc/misc-restore-4k.bin", {}).get("ok") is True
        and page_first32_zero
        and page_control == ANDROID_TEMPLATE_HEX
    )

    backup_checks: dict[str, Any] = {}
    misc_backup = BACKUP_DIR / "misc.bin"
    gpt_backup = BACKUP_DIR / "gpt.bin"
    boot_b_backup = BACKUP_DIR / "boot_b.bin"
    for name, path, expected in (
        ("misc.bin", misc_backup, EXPECTED_BACKUP_MISC),
        ("gpt.bin", gpt_backup, EXPECTED_BACKUP_GPT),
    ):
        if not path.is_file():
            backup_checks[name] = {"ok": False, "error": "missing"}
            continue
        size = path.stat().st_size
        digest = file_sha256(path)
        backup_checks[name] = {
            "ok": size == expected[0] and digest == expected[1],
            "size": size,
            "sha256": digest,
        }
    if boot_b_backup.is_file():
        prefix = file_sha256(boot_b_backup, limit=48 * 1024 * 1024)
        backup_checks["boot_b.prefix48"] = {
            "ok": prefix == EXPECTED_BOOT_B_PREFIX48_SHA256,
            "sha256": prefix,
        }
    else:
        backup_checks["boot_b.prefix48"] = {"ok": False, "error": "missing"}

    brom_devices = _as_list(inventory.get("BromDevices"))
    spd_processes = _as_list(inventory.get("SpdProcesses"))
    serial_ports = [str(x) for x in _as_list(inventory.get("SerialPorts"))]
    usb_serial_ports = discover_usb_serial_ports(inventory)
    static_ok = all(item.get("ok") for item in assets.values()) and restore_page_valid
    backup_ok = all(item.get("ok") for item in backup_checks.values())
    elevated = bool(inventory.get("Elevated"))
    return {
        "static_toolchain_ok": static_ok,
        "local_backup_ok": backup_ok,
        "assets": assets,
        "restore_page": {
            "valid": restore_page_valid,
            "first_32_bytes_zero": page_first32_zero,
            "control_hex": page_control,
        },
        "local_backup": backup_checks,
        "host": {
            "elevated": elevated,
            "brom_device_count": len(brom_devices),
            "brom_devices": brom_devices,
            "spd_dump_running": len(spd_processes),
            "serial_ports": serial_ports,
            "usb_serial_ports": usb_serial_ports,
        },
        "brom_handshake_tested": False,
        "brom_handshake_note": (
            "Linux 运行态不能证明 BROM 握手；进入下载模式需要按 SOP 由人工按键，"
            "且必须使用唯一入口 tools/rescue-fix.ps1。"
        ),
        "ready_for_rescue_checkonly": bool(
            static_ok and backup_ok and len(spd_processes) == 0
        ),
        "ready_for_rescue_write": bool(
            static_ok and backup_ok and len(spd_processes) == 0 and elevated
        ),
    }


def reviewed_deployed_files(snapshot: dict[str, Any]) -> dict[str, Any]:
    files = snapshot.get("files") or {}
    rows: dict[str, Any] = {}
    all_ok = True
    for path, (kind, expected) in EXPECTED_DEPLOYED_FILES.items():
        actual = files.get(path)
        ok = isinstance(actual, dict) and actual.get("kind") == kind and actual.get("value") == expected
        rows[path] = {
            "ok": ok,
            "expected_kind": kind,
            "expected": expected,
            "actual": actual,
        }
        all_ok = all_ok and ok
    return {"ok": all_ok, "files": rows}


def _status_pair(snapshot: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[str]]:
    ubus = snapshot.get("ubus_nxboot")
    helper = snapshot.get("helper_status")
    reasons: list[str] = []
    if not isinstance(ubus, dict):
        reasons.append("ubus nxboot status unavailable")
    if not isinstance(helper, dict):
        reasons.append("helper status unavailable")
    if isinstance(ubus, dict) and isinstance(helper, dict):
        if ubus.get("profile") != "nx302j":
            reasons.append("ubus status profile is not nx302j")
        for key in (
            "ok",
            "profile",
            "default",
            "default_intent",
            "next_boot",
            "control_hex",
            "warning",
            "linux_slot",
            "android_slot",
            "linux_successful",
            "android_b_preserved",
            "bounded_trial_required",
            "pending_android_once",
            "automatic_return",
            "return_contract",
            "reboot_scheduled",
        ):
            if ubus.get(key) != helper.get(key):
                reasons.append(f"ubus/helper mismatch on {key}")
    return ubus, helper, reasons


def _common_status_reasons(status: dict[str, Any] | None) -> list[str]:
    reasons: list[str] = []
    if not isinstance(status, dict):
        return ["status object missing"]
    if status.get("ok") not in (1, True):
        reasons.append("status.ok is not true")
    if status.get("profile") != "nx302j":
        reasons.append("status.profile is not nx302j")
    if status.get("linux_successful") is not False:
        reasons.append("linux_successful must remain false")
    if status.get("android_b_preserved") is not True:
        reasons.append("android_b_preserved must remain true")
    if status.get("bounded_trial_required") is not True:
        reasons.append("bounded_trial_required must be true")
    if status.get("automatic_return") is not False:
        reasons.append("automatic_return must be false")
    if status.get("reboot_scheduled") is not False:
        reasons.append("reboot_scheduled must be false")
    if status.get("linux_slot") != "a" or status.get("android_slot") != "b":
        reasons.append("slot roles must be Linux A / Android B")
    capabilities = status.get("capabilities")
    if isinstance(capabilities, dict):
        if capabilities.get("linux_success_marking") is not False:
            reasons.append("helper claims linux_success marking capability")
        if capabilities.get("reboot_scheduling") is not False:
            reasons.append("helper claims reboot scheduling capability")
    return reasons


def evaluate_persistent_android_once(value: Any) -> dict[str, Any]:
    reasons: list[str] = []
    request_id = None
    if not isinstance(value, str) or not value.strip():
        return {
            "ok": False,
            "request_id": None,
            "reasons": ["persistent android-once handoff marker is missing"],
        }
    if value.strip() == "MISSING":
        return {
            "ok": False,
            "request_id": None,
            "reasons": ["persistent android-once handoff marker is missing"],
        }
    lines = value.replace("\r", "").splitlines()
    if len(lines) != 4:
        reasons.append("persistent android-once handoff marker must have four lines")
    expected = (
        "destination=android",
        "persistent_default=linux",
        "automatic_return=agent",
    )
    for index, wanted in enumerate(expected):
        if index >= len(lines) or lines[index] != wanted:
            reasons.append("persistent android-once handoff marker content mismatch")
            break
    request_line = next((line for line in lines if line.startswith("request_id=")), "")
    request_id = request_line.partition("=")[2] if request_line else None
    if (
        request_id is None
        or re.fullmatch(r"[A-Za-z0-9._-]{8,64}", request_id) is None
    ):
        reasons.append("persistent android-once request id is invalid")
    return {
        "ok": not reasons,
        "request_id": request_id,
        "reasons": reasons,
    }


def return_agent_status(adb_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    value = (adb_snapshot or {}).get("return_agent")
    if not isinstance(value, dict):
        return {
            "installed": False,
            "version": None,
            "consumed_request_id": None,
            "last_result": None,
            "reasons": ["Android return agent state unavailable"],
        }
    installed = value.get("installed") is True
    reasons = [] if installed else ["Android return agent is not installed"]
    return {
        "installed": installed,
        "version": value.get("version"),
        "consumed_request_id": value.get("consumed_request_id"),
        "last_result": value.get("last_result"),
        "reasons": reasons,
    }


def assess_guard(snapshot: dict[str, Any]) -> dict[str, Any]:
    runtime = snapshot.get("runtime") or {}
    run_text = snapshot.get("trial_guard_run") or ""
    health_marker = snapshot.get("health_marker") or ""
    boot_id = snapshot.get("boot_id")
    expected_health = f"NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot={boot_id}"
    processes = snapshot.get("guard_processes") or []
    new_guard = "NX302J_HEALTH_GUARD_V2" in run_text
    script_has_health_gate = all(
        token in run_text
        for token in (
            "health-ok",
            GUARD_HEALTH_MAGIC,
            "boot-id",
            "reboot -f",
        )
    )
    guard_boot_id = str(snapshot.get("guard_boot_id") or "").strip()
    guard_boot_id_matches = guard_boot_id == str(boot_id)
    live_health = (
        runtime.get("/run/.trial-guard/health-ok") == "FILE"
        and health_marker.strip() == expected_health
    )
    ready = bool(
        processes
        and script_has_health_gate
        and live_health
        and (not new_guard or guard_boot_id_matches)
    )
    return {
        "processes": processes,
        "run_present": runtime.get("/run/.trial-guard/run") == "FILE",
        "run_has_health_gate": script_has_health_gate,
        "new_guard": new_guard,
        "guard_boot_id": guard_boot_id or None,
        "guard_boot_id_matches": guard_boot_id_matches,
        "stay_present": runtime.get("/run/stay") == "FILE",
        "health_marker_present": runtime.get("/run/.trial-guard/health-ok") == "FILE",
        "health_marker_live": live_health,
        "cancelled_present": runtime.get("/run/.trial-guard/cancelled") == "FILE",
        "guard_cancelled": snapshot.get("guard_cancelled") or "",
        "guard_healthy": snapshot.get("guard_healthy") or "",
        "ready_for_automatic_health_gated_fallback": ready,
        "note": (
            "该字段仅描述当前运行态的 180 秒健康门禁。默认 OpenWrt 启动不一定会启动该守卫；"
            "不能把当前缺少健康门禁解释为 LK 回退已失败或成功。"
        ),
    }


def evaluate_openwrt_ready(snapshot: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if not snapshot.get("reachable"):
        reasons.append(str(snapshot.get("error") or "primary SSH unreachable"))
        return {"ok": False, "ready_for_reboot": False, "reasons": reasons}

    ubus, helper, pair_reasons = _status_pair(snapshot)
    reasons.extend(pair_reasons)
    reasons.extend(_common_status_reasons(ubus or helper))
    status = ubus or helper or {}
    if status.get("default") != "openwrt" or status.get("default_intent") != "linux":
        reasons.append("persistent default is not OpenWrt/linux")
    if status.get("next_boot") != "openwrt":
        reasons.append("next_boot is not openwrt")
    if status.get("warning") not in (None, "none"):
        reasons.append(f"helper warning is {status.get('warning')!r}")
    if status.get("pending_android_once") is not False:
        reasons.append("android_once is pending")
    if status.get("reboot_required") is not False:
        reasons.append("helper reports reboot_required")
    if snapshot.get("intent") != "linux":
        reasons.append("persistent intent file is not linux")
    if snapshot.get("slot_file") != "a":
        reasons.append("runtime slot file is not a")
    if "e5.openwrt=" in str(snapshot.get("cmdline") or ""):
        reasons.append("current kernel is an e5.openwrt= trial image")
    if not str(snapshot.get("uname") or "").startswith("Linux "):
        reasons.append("primary transport is not Linux")

    page_hex = snapshot.get("control_hex")
    if page_hex != LINUX_TRIAL_HEX:
        reasons.append("misc control page is not the reviewed Linux trial template 2f/1e")
    if isinstance(status, dict) and status.get("control_hex") != page_hex:
        reasons.append("helper status control_hex differs from independent misc read")
    control = decode_control(page_hex)
    if not control:
        reasons.append("control block cannot be decoded")
    else:
        if not (
            control["magic"] == "BCAB"
            and control["version"] == 1
            and control["slot_count"] == 2
            and control["crc_ok"]
            and control["suffix"] == "_a"
            and control["a"]["successful"] is False
            and control["a"]["tries"] == 2
            and control["b"]["successful"] is False
            and control["b"]["tries"] == 1
            and control["a"]["priority"] > control["b"]["priority"]
        ):
            reasons.append("decoded Linux trial control invariants failed")
        if (
            control["a"]["raw_hex"] == "2f"
            and control["b"]["raw_hex"] == "1e"
        ) is False:
            reasons.append("Linux trial control bytes are not the fixed 2f/1e pair")

    reviewed = reviewed_deployed_files(snapshot)
    if not reviewed["ok"]:
        reasons.append("one or more deployed boot-compat files differ from reviewed hashes")
    if snapshot.get("boot_b_prefix48_sha256") != EXPECTED_BOOT_B_PREFIX48_SHA256:
        reasons.append("boot_b first 48 MiB differs from the local Android B backup")
    if not snapshot.get("boot_b_prefix48_sha256"):
        reasons.append("boot_b hash unavailable")
    persistent_once = evaluate_persistent_android_once(
        snapshot.get("persistent_once_marker")
    )
    if persistent_once["ok"]:
        reasons.append("stale persistent android-once handoff marker is present")
    return {
        "ok": not reasons,
        "ready_for_reboot": not reasons,
        "reasons": reasons,
        "control": control,
        "reviewed_files": reviewed,
        "status": status,
        "persistent_android_once": persistent_once,
    }


def evaluate_android_once_armed(snapshot: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if not snapshot.get("reachable"):
        reasons.append(str(snapshot.get("error") or "primary SSH unreachable"))
        return {"ok": False, "armed": False, "reasons": reasons}
    ubus, helper, pair_reasons = _status_pair(snapshot)
    reasons.extend(pair_reasons)
    reasons.extend(_common_status_reasons(ubus or helper))
    status = ubus or helper or {}
    if status.get("default") != "openwrt" or status.get("default_intent") != "linux":
        reasons.append("persistent default must remain OpenWrt/linux")
    if status.get("next_boot") != "android":
        reasons.append("next_boot is not android")
    if status.get("pending_android_once") is not True:
        reasons.append("pending_android_once is not true")
    if status.get("return_contract") != "android_handoff_required":
        reasons.append("return_contract does not require Android-side handoff")
    if status.get("reboot_required") is not True:
        reasons.append("helper should report reboot_required")
    if status.get("warning") not in (None, "none"):
        reasons.append(f"helper warning is {status.get('warning')!r}")
    if snapshot.get("intent") != "linux":
        reasons.append("persistent intent file is not linux")
    if "e5.openwrt=" in str(snapshot.get("cmdline") or ""):
        reasons.append("current kernel is an e5.openwrt= trial image")
    if not str(snapshot.get("uname") or "").startswith("Linux "):
        reasons.append("primary transport is not Linux")

    page_hex = snapshot.get("control_hex")
    if page_hex != ANDROID_TEMPLATE_HEX:
        reasons.append("misc control page is not the reviewed Android B template 1e/9f")
    if isinstance(status, dict) and status.get("control_hex") != page_hex:
        reasons.append("helper status control_hex differs from independent misc read")
    control = decode_control(page_hex)
    if not control:
        reasons.append("control block cannot be decoded")
    else:
        if not (
            control["magic"] == "BCAB"
            and control["version"] == 1
            and control["slot_count"] == 2
            and control["crc_ok"]
            and control["suffix"] == "_b"
            and control["a"]["successful"] is False
            and control["b"]["successful"] is True
            and control["b"]["tries"] == 1
            and control["b"]["priority"] > control["a"]["priority"]
        ):
            reasons.append("decoded Android B control invariants failed")
        if (
            control["a"]["raw_hex"] == "1e"
            and control["b"]["raw_hex"] == "9f"
        ) is False:
            reasons.append("Android B control bytes are not the fixed 1e/9f pair")
    runtime = snapshot.get("runtime") or {}
    if runtime.get("/run/e5linux/android-once") != "FILE":
        reasons.append("android-once tmpfs marker is not a regular file")
    if "MISSING" in str(snapshot.get("once_marker") or "") or not snapshot.get("once_marker"):
        reasons.append("android-once marker content unavailable")
    persistent_once = evaluate_persistent_android_once(
        snapshot.get("persistent_once_marker")
    )
    if not persistent_once["ok"]:
        reasons.extend(persistent_once["reasons"])
    reviewed = reviewed_deployed_files(snapshot)
    if not reviewed["ok"]:
        reasons.append("one or more deployed boot-compat files differ from reviewed hashes")
    if snapshot.get("boot_b_prefix48_sha256") != EXPECTED_BOOT_B_PREFIX48_SHA256:
        reasons.append("boot_b first 48 MiB differs from the local Android B backup")
    return {
        "ok": not reasons,
        "armed": not reasons,
        "reasons": reasons,
        "control": control,
        "reviewed_files": reviewed,
        "status": status,
        "persistent_android_once": persistent_once,
        "request_id": persistent_once.get("request_id"),
    }


def evaluate_openwrt_post(snapshot: dict[str, Any], old_boot_id: str) -> dict[str, Any]:
    base = evaluate_openwrt_ready(snapshot)
    reasons = list(base.get("reasons") or [])
    if not snapshot.get("boot_id") or snapshot.get("boot_id") == old_boot_id:
        reasons.append("boot ID did not change across reboot")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "control_rearmed_to_trial": snapshot.get("control_hex") == LINUX_TRIAL_HEX,
        "boot_id_changed": snapshot.get("boot_id") != old_boot_id,
        "boot_b_preserved": snapshot.get("boot_b_prefix48_sha256")
        == EXPECTED_BOOT_B_PREFIX48_SHA256,
        "persistent_android_once_cleared": not evaluate_persistent_android_once(
            snapshot.get("persistent_once_marker")
        )["ok"],
        "guard": assess_guard(snapshot),
        "snapshot": snapshot,
    }


def evaluate_android_post(adb_snapshot: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    warnings: list[str] = []
    if not adb_snapshot.get("available"):
        reasons.append(str(adb_snapshot.get("error") or "adb snapshot unavailable"))
    if adb_snapshot.get("slot_suffix") != "_b":
        reasons.append("Android ro.boot.slot_suffix is not _b")
    identity_text = f"{adb_snapshot.get('model', '')} {adb_snapshot.get('build', '')}"
    if "NX302J" not in identity_text.upper():
        reasons.append("Android model/build does not identify NX302J")
    control_hex = adb_snapshot.get("control_hex")
    control = decode_control(control_hex)
    if control_hex not in ANDROID_POSTBOOT_HEXES:
        reasons.append("Android-side misc control block is not an allowed Android B record")
    elif not control or not (
        control["magic"] == "BCAB"
        and control["version"] == 1
        and control["slot_count"] == 2
        and control["crc_ok"]
        and control["suffix"] == "_b"
        and control["b"]["successful"] is True
        and control["b"]["priority"] > control["a"]["priority"]
    ):
        reasons.append("decoded Android B post-boot control invariants failed")
    else:
        if control["a"]["successful"]:
            if control_hex == ANDROID_LEGACY_HEX:
                warnings.append(
                    "legacy Android B control keeps A successful=1; before any Linux trial "
                    "both success bits must be cleared"
                )
            else:
                reasons.append("unexpected Linux A successful bit in Android B control")
    if not adb_snapshot.get("boot_id"):
        reasons.append("Android boot ID unavailable")
    agent = return_agent_status(adb_snapshot)
    return {
        "ok": not reasons,
        "reasons": reasons,
        "warnings": warnings,
        "android_slot_b": adb_snapshot.get("slot_suffix") == "_b",
        "boot_completed": adb_snapshot.get("boot_completed") == "1",
        "return_agent": agent,
        "control": control,
        "adb": adb_snapshot,
    }


def evaluate_android_auto_return_post(
    snapshot: dict[str, Any],
    old_boot_id: str,
    android_snapshot: dict[str, Any] | None,
    request_id: str | None,
) -> dict[str, Any]:
    openwrt_post = evaluate_openwrt_post(snapshot, old_boot_id)
    reasons = list(openwrt_post.get("reasons") or [])
    android_post = evaluate_android_post(android_snapshot or {})
    if not android_post.get("ok"):
        reasons.extend(
            "Android B evidence unavailable before return: " + reason
            for reason in android_post.get("reasons") or []
        )
    if not android_post.get("boot_completed"):
        reasons.append("Android sys.boot_completed=1 was not observed before return")
    agent = return_agent_status(android_snapshot)
    if not agent.get("installed"):
        reasons.extend(agent.get("reasons") or [])
    consumed = agent.get("consumed_request_id")
    if request_id and consumed and consumed != request_id:
        reasons.append("Android return agent consumed a different request id")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "boot_id_changed": openwrt_post.get("boot_id_changed"),
        "control_rearmed_to_trial": openwrt_post.get("control_rearmed_to_trial"),
        "boot_b_preserved": openwrt_post.get("boot_b_preserved"),
        "persistent_android_once_cleared": openwrt_post.get(
            "persistent_android_once_cleared"
        ),
        "request_id": request_id,
        "android_snapshot": android_snapshot,
        "android_post": android_post,
        "return_agent": agent,
        "openwrt_post": openwrt_post,
        "snapshot": snapshot,
    }


def assess_backup_management(
    backend: Any,
    inventory: dict[str, Any],
    primary_boot_id: str | None,
    *,
    probe_wifi: bool = True,
) -> dict[str, Any]:
    wifi_candidates = discover_wifi_source_ips(inventory)
    serial_ports = discover_usb_serial_ports(inventory)
    wifi: dict[str, Any] = {
        "available": bool(wifi_candidates),
        "candidates": wifi_candidates,
        "probe": None,
    }
    if probe_wifi and len(wifi_candidates) == 1:
        result = backend.probe_wifi(wifi_candidates[0]["ip"])
        result["matches_primary_boot"] = bool(
            result.get("ok") and primary_boot_id and result.get("boot_id") == primary_boot_id
        )
        wifi["probe"] = result
    elif probe_wifi and len(wifi_candidates) > 1:
        wifi["note"] = "多个 Wi-Fi 候选，拒绝自动选择；请显式传 --wifi-source-ip。"
    return {
        "wifi": wifi,
        "serial": {
            "available": bool(serial_ports),
            "usb_ports": serial_ports,
            "probe": None,
            "note": "串口仅在显式选择 --backup-management serial 时发送只读回显探针。",
        },
    }


def _probe_requested_backup(
    backend: Any,
    inventory: dict[str, Any],
    primary_boot_id: str,
    management: str,
    *,
    wifi_source_ip: str | None = None,
    serial_port: str | None = None,
) -> dict[str, Any]:
    if management == "wifi":
        candidates = discover_wifi_source_ips(inventory)
        if wifi_source_ip:
            if not any(item["ip"] == wifi_source_ip for item in candidates):
                return {
                    "ok": False,
                    "kind": "wifi",
                    "error": "指定地址未匹配到本机 Up 状态的独立 Wi-Fi 适配器，或仍属于 USB/NCM。",
                }
            source_ip = wifi_source_ip
        elif len(candidates) == 1:
            source_ip = candidates[0]["ip"]
        elif not candidates:
            return {"ok": False, "kind": "wifi", "error": "未发现可用的独立 Wi-Fi 源地址"}
        else:
            return {
                "ok": False,
                "kind": "wifi",
                "error": "存在多个 Wi-Fi 候选，请显式指定 --wifi-source-ip",
            }
        result = backend.probe_wifi(source_ip)
        result["kind"] = "wifi"
        result["fresh"] = True
        result["matches_primary_boot"] = bool(
            result.get("ok") and result.get("boot_id") == primary_boot_id
        )
        result["ok"] = bool(result.get("ok") and result.get("matches_primary_boot"))
        if not result["ok"] and "error" not in result:
            result["error"] = "备用 Wi-Fi 管理探针失败或 boot ID 与主通道不一致"
        return result

    if management == "serial":
        ports = discover_usb_serial_ports(inventory)
        if serial_port:
            normalized = serial_port.upper()
            if normalized not in ports:
                return {
                    "ok": False,
                    "kind": "serial",
                    "error": f"指定串口 {serial_port} 未匹配到本机 USB 串口设备",
                }
            selected = normalized
        elif len(ports) == 1:
            selected = ports[0]
        elif not ports:
            return {"ok": False, "kind": "serial", "error": "未发现本机 USB 串口"}
        else:
            return {
                "ok": False,
                "kind": "serial",
                "error": "存在多个 USB 串口候选，请显式指定 --serial-port",
            }
        result = backend.probe_serial(selected)
        result["kind"] = "serial"
        result["fresh"] = True
        result["matches_primary_boot"] = bool(
            result.get("ok") and result.get("boot_id") == primary_boot_id
        )
        result["ok"] = bool(result.get("ok") and result.get("matches_primary_boot"))
        if not result["ok"] and "error" not in result:
            result["error"] = "备用串口管理探针失败或 boot ID 与主通道不一致"
        return result
    return {"ok": False, "kind": management, "error": "unsupported backup management"}


def _inspect_command(args: argparse.Namespace, backend: Any, out: TextIO) -> int:
    inventory = backend.host_inventory()
    rescue = evaluate_rescue(inventory)
    primary = backend.remote_full()
    helper_probe = None
    if primary.get("reachable") and hasattr(backend, "query_helper_status"):
        helper_probe = backend.query_helper_status()
        helper_payload = helper_probe.get("payload") if isinstance(helper_probe, dict) else None
        if isinstance(helper_payload, dict):
            primary["helper_status"] = helper_payload
            primary["helper_probe"] = {
                "returncode": helper_probe.get("returncode"),
                "payload_parsed": True,
            }
        else:
            primary["helper_probe"] = {
                "returncode": helper_probe.get("returncode") if isinstance(helper_probe, dict) else None,
                "payload_parsed": False,
                "stderr": helper_probe.get("stderr") if isinstance(helper_probe, dict) else None,
            }
    adb_devices: list[dict[str, str]] = []
    adb_probe_note = "primary OpenWrt reachable; ADB probe skipped to avoid touching USB gadget"
    adb_snapshot = None
    if not primary.get("reachable"):
        adb_probe_note = "primary unavailable; ADB probed read-only"
        adb_devices = backend.adb_list()
        new_serials = [item["serial"] for item in adb_devices if item.get("state") == "device"]
        if len(new_serials) == 1:
            adb_snapshot = backend.adb_snapshot(new_serials[0])
        getattr(backend, "adb_stop", lambda: None)()

    backup = None
    if primary.get("reachable") and not args.skip_backup_probe:
        backup = assess_backup_management(
            backend,
            inventory,
            primary.get("boot_id"),
            probe_wifi=True,
        )

    report: dict[str, Any] = {
        "mode": "inspect",
        "dry_run": True,
        "state_changes_attempted": False,
        "scenario": args.scenario,
        "rescue": rescue,
        "backup_management": backup,
        "helper_probe": helper_probe,
        "adb_devices": adb_devices,
        "adb_probe_note": adb_probe_note,
    }
    if primary.get("reachable"):
        report["primary"] = primary
        report["guard"] = assess_guard(primary)
        report["default_openwrt"] = evaluate_openwrt_ready(primary)
        report["android_once"] = evaluate_android_once_armed(primary)
        report["reviewed_deployed_files"] = reviewed_deployed_files(primary)
        report["current_boot_contract"] = {
            "default": primary.get("intent"),
            "next_boot": (primary.get("ubus_nxboot") or {}).get("next_boot"),
            "control_hex": primary.get("control_hex"),
            "control": decode_control(primary.get("control_hex")),
            "slot_file": primary.get("slot_file"),
            "boot_a_prefix48_sha256": primary.get("boot_a_prefix48_sha256"),
            "boot_b_prefix48_sha256": primary.get("boot_b_prefix48_sha256"),
            "linux_successful": (primary.get("ubus_nxboot") or {}).get("linux_successful"),
            "android_b_preserved": (primary.get("ubus_nxboot") or {}).get("android_b_preserved"),
            "pending_android_once": (primary.get("ubus_nxboot") or {}).get(
                "pending_android_once"
            ),
            "persistent_android_once": evaluate_persistent_android_once(
                primary.get("persistent_once_marker")
            ),
            "handoff_sync_processes": primary.get("handoff_sync_processes") or [],
        }
        status = primary.get("ubus_nxboot") or {}
        if status.get("next_boot") == "android" and status.get("pending_android_once") is True:
            report["verdict"] = "ANDROID_ONCE_ARMED_WAITING_FOR_REBOOT"
        elif status.get("next_boot") == "openwrt" and report["default_openwrt"]["ok"]:
            report["verdict"] = "DEFAULT_OPENWRT_PRECHECK_OK_NOT_YET_CROSS_REBOOT"
        else:
            report["verdict"] = "BOOT_CONTRACT_REQUIRES_REVIEW"
        exit_code = 0
    else:
        report["primary"] = primary
        if adb_snapshot:
            android_post = evaluate_android_post(adb_snapshot)
            report["android_postboot"] = android_post
            if android_post["ok"]:
                report["verdict"] = (
                    "ANDROID_B_RETURN_AGENT_INSTALLED"
                    if android_post["return_agent"]["installed"]
                    else "ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN"
                )
            else:
                report["verdict"] = "ANDROID_VISIBLE_BUT_CONTROL_UNRESOLVED"
            exit_code = 0
        else:
            report["verdict"] = "DEVICE_NOT_REACHABLE_BY_PRIMARY_OR_ADB"
            exit_code = 1

    if args.json:
        out.write(canonical_json(report) + "\n")
    else:
        _write_human_inspect(report, out)
    return exit_code


def _write_human_inspect(report: dict[str, Any], out: TextIO) -> None:
    out.write("NX302J boot acceptance · inspect · READ-ONLY · dry-run\n")
    adb_note = report.get("adb_probe_note")
    if adb_note:
        out.write(f"adb_probe: {adb_note}\n")
    primary = report.get("primary") or {}
    if primary.get("reachable"):
        out.write(f"primary: boot_id={primary.get('boot_id')} slot={primary.get('slot_file')}\n")
        status = primary.get("ubus_nxboot") or {}
        out.write(
            "nxboot: "
            f"default={status.get('default')} next={status.get('next_boot')} "
            f"page={primary.get('control_hex')} "
            f"linux_successful={status.get('linux_successful')} "
            f"android_b_preserved={status.get('android_b_preserved')} "
            f"pending_android_once={status.get('pending_android_once')} "
            f"automatic_return={status.get('automatic_return')}\n"
        )
        out.write(
            f"boot_b: prefix48={primary.get('boot_b_prefix48_sha256')} "
            f"matches_backup={primary.get('boot_b_prefix48_sha256') == EXPECTED_BOOT_B_PREFIX48_SHA256}\n"
        )
        out.write(
            f"reviewed_files_ok={report.get('reviewed_deployed_files', {}).get('ok')} "
            f"default_openwrt_precheck_ok={report.get('default_openwrt', {}).get('ok')} "
            f"android_once_armed={report.get('android_once', {}).get('armed')} "
            f"persistent_handoff={report.get('android_once', {}).get('persistent_android_once', {}).get('ok')}\n"
        )
        helper_probe = report.get("helper_probe") or {}
        out.write(
            f"helper_status_probe: rc={helper_probe.get('returncode')} "
            f"parsed={(helper_probe.get('payload') is not None)}\n"
        )
        guard = report.get("guard") or {}
        out.write(
            f"guard: processes={len(guard.get('processes') or [])} "
            f"script_health_gate={guard.get('run_has_health_gate')} "
            f"boot_id_matches={guard.get('guard_boot_id_matches')} "
            f"live_health_marker={guard.get('health_marker_live')} "
            f"automatic_health_gated_ready={guard.get('ready_for_automatic_health_gated_fallback')}\n"
        )
        handoff = report.get("current_boot_contract", {}).get("handoff_sync_processes") or []
        out.write(f"handoff_sync: processes={len(handoff)}\n")
    else:
        out.write(f"primary: unavailable ({primary.get('error')})\n")
        if report.get("android_postboot"):
            out.write(f"android_postboot: {canonical_json(report['android_postboot'])}\n")
    backup = report.get("backup_management")
    if backup:
        wifi = backup.get("wifi") or {}
        probe = wifi.get("probe") or {}
        out.write(
            "backup_wifi: "
            f"available={wifi.get('available')} candidates={[c.get('ip') for c in wifi.get('candidates', [])]} "
            f"probe_ok={probe.get('ok')} same_boot={probe.get('matches_primary_boot')}\n"
        )
        serial = backup.get("serial") or {}
        out.write(f"backup_serial_candidates: {serial.get('usb_ports')}\n")
    rescue = report.get("rescue") or {}
    out.write(
        "rescue: "
        f"static_toolchain_ok={rescue.get('static_toolchain_ok')} "
        f"local_backup_ok={rescue.get('local_backup_ok')} "
        f"restore_page_valid={(rescue.get('restore_page') or {}).get('valid')} "
        f"host_elevated={(rescue.get('host') or {}).get('elevated')} "
        f"brom_nodes={(rescue.get('host') or {}).get('brom_device_count')} "
        f"rescue_checkonly_ready={rescue.get('ready_for_rescue_checkonly')} "
        f"rescue_write_ready={rescue.get('ready_for_rescue_write')} "
        f"brom_handshake_tested={rescue.get('brom_handshake_tested')}\n"
    )
    if report.get("android_postboot"):
        out.write(f"android_postboot: {canonical_json(report['android_postboot'])}\n")
    out.write(f"verdict: {report.get('verdict')}\n")
    out.write("note: inspect 只证明当前运行态与前置合同，不能替代跨重启后的新 boot_id 证据。\n")


def _arm_command(args: argparse.Namespace, backend: Any, out: TextIO) -> int:
    snapshot = backend.remote_full()
    report: dict[str, Any] = {
        "mode": "arm",
        "target": args.target,
        "dry_run": not args.execute_arm,
        "state_changes_attempted": False,
        "required_confirmation": ARM_CONFIRMATION,
        "planned_helper": f"{HELPER_PATH} {args.target}",
        "before": snapshot,
    }
    if not snapshot.get("reachable"):
        report["error"] = "primary OpenWrt SSH unavailable"
        _write_result(report, args.json, out)
        return 1

    reviewed = reviewed_deployed_files(snapshot)
    report["reviewed_deployed_files"] = reviewed
    report["before_openwrt_ready"] = evaluate_openwrt_ready(snapshot)
    report["before_android_once_armed"] = evaluate_android_once_armed(snapshot)
    if not args.execute_arm:
        report["result"] = "DRY_RUN_NO_HELPER_CALLED"
        _write_result(report, args.json, out)
        return 0
    if args.confirm_arm != ARM_CONFIRMATION:
        report["error"] = "missing or incorrect --confirm-arm token; nothing changed"
        report["result"] = "REFUSED_SAFETY_GATE"
        _write_result(report, args.json, out)
        return 2
    if not reviewed["ok"]:
        report["error"] = "deployed helper hashes differ from reviewed sources; nothing changed"
        report["result"] = "REFUSED_UNREVIEWED_HELPER"
        _write_result(report, args.json, out)
        return 2
    if args.target == "default-openwrt":
        if "e5.openwrt=" in str(snapshot.get("cmdline") or ""):
            report["error"] = "refuse to call default-openwrt from e5.openwrt= trial image"
            report["result"] = "REFUSED_TRIAL_IMAGE"
            _write_result(report, args.json, out)
            return 3
    elif not report["before_openwrt_ready"]["ok"]:
        report["error"] = "android-once requires clean default-OpenWrt bounded-trial preconditions"
        report["result"] = "REFUSED_PRECONDITION"
        _write_result(report, args.json, out)
        return 3

    report["state_changes_attempted"] = True
    try:
        report["helper_reply"] = backend.run_remote_helper(args.target)
    except Exception as exc:
        report["error"] = f"helper invocation failed: {exc}"
        report["result"] = "HELPER_TRANSPORT_FAILED"
        _write_result(report, args.json, out)
        return 1
    after = backend.remote_full()
    report["after"] = after
    if args.target == "default-openwrt":
        verification = evaluate_openwrt_ready(after)
    else:
        verification = evaluate_android_once_armed(after)
        attempts = 0
        while (
            not verification.get("ok")
            and attempts < 10
            and hasattr(backend, "sleep")
        ):
            backend.sleep(0.5)
            after = backend.remote_full()
            report["after"] = after
            verification = evaluate_android_once_armed(after)
            attempts += 1
        report["handoff_marker_wait_attempts"] = attempts
    report["verification"] = verification
    report["ok"] = bool(verification.get("ok"))
    report["result"] = "VERIFIED" if report["ok"] else "POSTCONDITION_NOT_VERIFIED"
    _write_result(report, args.json, out)
    return 0 if report["ok"] else 4


def _write_result(report: dict[str, Any], as_json: bool, out: TextIO) -> None:
    if as_json:
        out.write(canonical_json(report) + "\n")
        return
    out.write(
        f"NX302J boot acceptance · {report.get('mode')} · "
        f"{'DRY-RUN' if report.get('dry_run') else 'EXECUTE'}\n"
    )
    out.write(f"result: {report.get('result')}\n")
    if report.get("error"):
        out.write(f"error: {report['error']}\n")
    if report.get("planned_helper"):
        out.write(f"planned: {report['planned_helper']}\n")
    if report.get("target"):
        out.write(f"target: {report['target']}\n")
    if report.get("verdict"):
        out.write(f"verdict: {report['verdict']}\n")
    if report.get("observation"):
        out.write(f"observation: {canonical_json(report['observation'])}\n")


def _record_observation(
    trace: list[dict[str, Any]],
    started: float,
    now: float,
    note: str,
    **fields: Any,
) -> None:
    entry = {"elapsed_seconds": round(max(0.0, now - started), 3), "note": note}
    entry.update(fields)
    trace.append(entry)


def _reboot_command(args: argparse.Namespace, backend: Any, out: TextIO) -> int:
    base_report: dict[str, Any] = {
        "mode": "reboot-and-observe",
        "target": args.target,
        "dry_run": not args.execute_reboot,
        "state_changes_attempted": False,
        "max_observe_seconds": args.max_observe_seconds,
        "hard_max_observe_seconds": MAX_OBSERVE_SECONDS,
        "required_high_risk_confirmation": REBOOT_CONFIRMATION,
        "backup_management_requested": args.backup_management,
        "policy": {
            "writes_misc_directly": False,
            "marks_linux_successful": False,
            "retries_reboot": False,
            "bounded_observation": True,
        },
    }
    if not args.execute_reboot:
        base_report["result"] = "DRY_RUN_NO_COMMAND_SENT"
        base_report["note"] = (
            "默认 dry-run。执行需同时提供 --execute-reboot、精确高危确认词、"
            "--backup-management wifi|serial，并通过新鲜备用管理探针。"
        )
        _write_result(base_report, args.json, out)
        return 0
    if args.high_risk_confirm != REBOOT_CONFIRMATION:
        base_report["result"] = "REFUSED_SAFETY_GATE"
        base_report["error"] = "missing or incorrect --high-risk-confirm token; no reboot sent"
        _write_result(base_report, args.json, out)
        return 2
    if not args.backup_management:
        base_report["result"] = "REFUSED_SAFETY_GATE"
        base_report["error"] = "--backup-management wifi|serial is required before reboot"
        _write_result(base_report, args.json, out)
        return 2

    inventory = backend.host_inventory()
    primary = backend.remote_full()
    base_report["before"] = primary
    if not primary.get("reachable"):
        base_report["result"] = "PRECONDITION_FAILED"
        base_report["error"] = "primary OpenWrt SSH unavailable"
        _write_result(base_report, args.json, out)
        return 3
    if args.target == "default-openwrt":
        precondition = evaluate_openwrt_ready(primary)
    else:
        precondition = evaluate_android_once_armed(primary)
    base_report["precondition"] = precondition
    if not precondition.get("ok"):
        base_report["result"] = "REFUSED_PRECONDITION"
        base_report["error"] = "; ".join(precondition.get("reasons") or [])
        _write_result(base_report, args.json, out)
        return 3

    backup_probe = _probe_requested_backup(
        backend,
        inventory,
        str(primary.get("boot_id")),
        args.backup_management,
        wifi_source_ip=args.wifi_source_ip,
        serial_port=args.serial_port,
    )
    base_report["backup_probe"] = backup_probe
    if not backup_probe.get("ok"):
        base_report["result"] = "REFUSED_BACKUP_MANAGEMENT_NOT_PROVEN"
        base_report["error"] = backup_probe.get("error")
        _write_result(base_report, args.json, out)
        return 2

    fresh = backend.remote_full()
    base_report["fresh_pre_reboot"] = fresh
    if args.target == "default-openwrt":
        fresh_precondition = evaluate_openwrt_ready(fresh)
    else:
        fresh_precondition = evaluate_android_once_armed(fresh)
    if (
        not fresh.get("reachable")
        or not fresh_precondition.get("ok")
        or fresh.get("boot_id") != primary.get("boot_id")
    ):
        base_report["fresh_precondition"] = fresh_precondition
        base_report["result"] = "REFUSED_STATE_CHANGED_DURING_PREFLIGHT"
        base_report["error"] = "boot state changed before reboot; no reboot sent"
        _write_result(base_report, args.json, out)
        return 3

    base_report["adb_policy"] = (
        "仅在预期 Android 启动且主 OpenWrt SSH 已不可达后才启动隔离端口 ADB 只读探针；"
        "默认 OpenWrt 路径不启动 ADB，避免干扰 USB NCM。"
    )
    base_report["rescue"] = evaluate_rescue(inventory)

    old_boot_id = str(primary.get("boot_id"))
    base_report["state_changes_attempted"] = True
    try:
        reboot_transport = backend.send_reboot()
    except Exception as exc:
        reboot_transport = {
            "attempted": False,
            "returncode": None,
            "stdout": "",
            "stderr": str(exc),
        }
    base_report["reboot_transport"] = reboot_transport
    if not reboot_transport.get("attempted"):
        base_report["result"] = "REBOOT_TRANSPORT_FAILED_NOT_SENT"
        base_report["error"] = reboot_transport.get("stderr")
        _write_result(base_report, args.json, out)
        return 1

    started = backend.monotonic()
    deadline = started + float(args.max_observe_seconds)
    trace: list[dict[str, Any]] = []
    final: dict[str, Any] = {}
    result = "INCONCLUSIVE_OBSERVATION_TIMEOUT"
    exit_code = 4
    adb_used = False
    adb_stopped = False
    android_seen = False
    android_boot_completed_seen = False
    android_snapshot: dict[str, Any] | None = None
    android_post: dict[str, Any] | None = None
    request_id = precondition.get("request_id")

    while True:
        now = backend.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            break
        timeout = max(1.0, min(10.0, remaining))
        light = backend.remote_light(timeout=timeout)
        if light.get("reachable"):
            new_boot_id = light.get("boot_id")
            if args.target == "default-openwrt":
                if new_boot_id and new_boot_id != old_boot_id:
                    full = backend.remote_full(timeout=max(1.0, min(45.0, deadline - backend.monotonic())))
                    post = evaluate_openwrt_post(full, old_boot_id)
                    _record_observation(
                        trace,
                        started,
                        backend.monotonic(),
                        "new OpenWrt boot observed",
                        boot_id=new_boot_id,
                        post_ok=post.get("ok"),
                    )
                    if post.get("ok"):
                        final = post
                        result = "PASS_DEFAULT_OPENWRT_CROSS_REBOOT"
                        exit_code = 0
                        break
                    # New boot is visible but S99/rearm may still be completing.
                else:
                    _record_observation(
                        trace,
                        started,
                        backend.monotonic(),
                        "old OpenWrt boot still answering",
                        boot_id=new_boot_id,
                    )
            else:
                if new_boot_id and new_boot_id != old_boot_id:
                    full = backend.remote_full(
                        timeout=max(1.0, min(45.0, deadline - backend.monotonic()))
                    )
                    if android_boot_completed_seen:
                        post = evaluate_android_auto_return_post(
                            full,
                            old_boot_id,
                            android_snapshot,
                            request_id,
                        )
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "new OpenWrt boot observed after Android B one-shot",
                            boot_id=new_boot_id,
                            post_ok=post.get("ok"),
                        )
                        if post.get("ok"):
                            final = post
                            result = "PASS_ANDROID_ONCE_AUTO_RETURN"
                            exit_code = 0
                            break
                    elif android_seen:
                        post = evaluate_openwrt_post(full, old_boot_id)
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "OpenWrt returned before Android sys.boot_completed=1",
                            boot_id=new_boot_id,
                            post_ok=post.get("ok"),
                            android_post=android_post,
                        )
                        final = {"post": post, "android_post": android_post}
                        result = "ANDROID_BOOT_INCOMPLETE_FELL_BACK_TO_OPENWRT"
                        exit_code = 5
                        break
                    else:
                        post = evaluate_openwrt_post(full, old_boot_id)
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "unexpected new OpenWrt boot after android-once",
                            boot_id=new_boot_id,
                            post=post,
                        )
                        final = {"post": post}
                        result = "UNEXPECTED_OPENWRT_BOOT_AFTER_ANDROID_ONCE"
                        exit_code = 5
                        break
                else:
                    _record_observation(
                        trace,
                        started,
                        backend.monotonic(),
                        "old OpenWrt boot still answering",
                        boot_id=new_boot_id,
                    )
        else:
            _record_observation(
                trace,
                started,
                backend.monotonic(),
                "primary OpenWrt SSH unavailable",
                error=light.get("error"),
            )
            if (
                args.target == "default-openwrt"
                and backup_probe.get("kind") == "wifi"
                and backup_probe.get("source_ip")
                and exit_code == 4
            ):
                remaining = deadline - backend.monotonic()
                if remaining > 0 and hasattr(backend, "wifi_snapshot"):
                    wifi_snapshot = backend.wifi_snapshot(
                        str(backup_probe["source_ip"]),
                        timeout=max(1.0, min(45.0, remaining)),
                    )
                    if wifi_snapshot.get("reachable"):
                        wifi_boot_id = wifi_snapshot.get("boot_id")
                        if wifi_boot_id and wifi_boot_id != old_boot_id:
                            post = evaluate_openwrt_post(wifi_snapshot, old_boot_id)
                            _record_observation(
                                trace,
                                started,
                                backend.monotonic(),
                                "new OpenWrt boot observed over Wi-Fi backup management",
                                boot_id=wifi_boot_id,
                                observed_via="wifi_backup",
                                post_ok=post.get("ok"),
                            )
                            if post.get("ok"):
                                post["observed_via"] = "wifi_backup"
                                final = post
                                result = "PASS_DEFAULT_OPENWRT_CROSS_REBOOT_VIA_WIFI_BACKUP"
                                exit_code = 0
                                break
                        else:
                            _record_observation(
                                trace,
                                started,
                                backend.monotonic(),
                                "Wi-Fi backup still sees old OpenWrt boot",
                                boot_id=wifi_boot_id,
                                observed_via="wifi_backup",
                            )
                    else:
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "Wi-Fi backup snapshot unavailable",
                            observed_via="wifi_backup",
                            error=wifi_snapshot.get("error"),
                        )
            elif (
                args.target == "android-once"
                and android_boot_completed_seen
                and backup_probe.get("kind") == "wifi"
                and backup_probe.get("source_ip")
                and exit_code == 4
            ):
                remaining = deadline - backend.monotonic()
                if remaining > 0 and hasattr(backend, "wifi_snapshot"):
                    wifi_snapshot = backend.wifi_snapshot(
                        str(backup_probe["source_ip"]),
                        timeout=max(1.0, min(45.0, remaining)),
                    )
                    if wifi_snapshot.get("reachable"):
                        wifi_boot_id = wifi_snapshot.get("boot_id")
                        if wifi_boot_id and wifi_boot_id != old_boot_id:
                            post = evaluate_android_auto_return_post(
                                wifi_snapshot,
                                old_boot_id,
                                android_snapshot,
                                request_id,
                            )
                            _record_observation(
                                trace,
                                started,
                                backend.monotonic(),
                                "OpenWrt auto-return observed over Wi-Fi backup management",
                                boot_id=wifi_boot_id,
                                observed_via="wifi_backup",
                                post_ok=post.get("ok"),
                            )
                            if post.get("ok"):
                                post["observed_via"] = "wifi_backup"
                                final = post
                                result = "PASS_ANDROID_ONCE_AUTO_RETURN_VIA_WIFI_BACKUP"
                                exit_code = 0
                                break
                    else:
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "Wi-Fi backup unavailable while Android is active",
                            observed_via="wifi_backup",
                            error=wifi_snapshot.get("error"),
                        )

        if (
            args.target == "android-once"
            and not light.get("reachable")
            and not android_boot_completed_seen
        ):
            remaining = deadline - backend.monotonic()
            if remaining <= 0:
                break
            adb_used = True
            adb_entries = backend.adb_list(timeout=max(1.0, min(8.0, remaining)))
            for entry in adb_entries:
                if entry.get("state") != "device":
                    _record_observation(
                        trace,
                        started,
                        backend.monotonic(),
                        "ADB device not ready",
                        serial=entry.get("serial"),
                        state=entry.get("state"),
                    )
                    continue
                adb_snapshot = backend.adb_snapshot(
                    str(entry.get("serial")),
                    timeout=max(1.0, min(12.0, deadline - backend.monotonic())),
                )
                post = evaluate_android_post(adb_snapshot)
                agent = post.get("return_agent") or return_agent_status(adb_snapshot)
                _record_observation(
                    trace,
                    started,
                    backend.monotonic(),
                    "Android device observed",
                    serial=entry.get("serial"),
                    slot=adb_snapshot.get("slot_suffix"),
                    control_hex=adb_snapshot.get("control_hex"),
                    post_ok=post.get("ok"),
                    boot_completed=adb_snapshot.get("boot_completed"),
                    return_agent_installed=agent.get("installed"),
                    consumed_request_id=agent.get("consumed_request_id"),
                )
                if post.get("ok"):
                    android_seen = True
                    android_snapshot = adb_snapshot
                    android_post = post
                    if adb_snapshot.get("boot_completed") == "1":
                        android_boot_completed_seen = True
                        if not adb_stopped:
                            getattr(backend, "adb_stop", lambda: None)()
                            adb_stopped = True
                        _record_observation(
                            trace,
                            started,
                            backend.monotonic(),
                            "Android B boot completed; waiting for return agent",
                            boot_id=adb_snapshot.get("boot_id"),
                            request_id=request_id,
                            return_agent_installed=agent.get("installed"),
                        )
                        break

        remaining = deadline - backend.monotonic()
        if remaining <= 0:
            break
        sleep_for = min(float(args.poll_interval), remaining)
        backend.sleep(sleep_for)

    if adb_used and not adb_stopped:
        getattr(backend, "adb_stop", lambda: None)()
        adb_stopped = True

    if exit_code == 4 and args.target == "android-once":
        if android_boot_completed_seen:
            result = "ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN"
            final = {
                "android_snapshot": android_snapshot,
                "android_post": android_post,
                "return_agent": return_agent_status(android_snapshot),
                "request_id": request_id,
            }
        elif android_seen:
            result = "ANDROID_B_VISIBLE_BOOT_COMPLETION_UNPROVEN"
            final = {
                "android_snapshot": android_snapshot,
                "android_post": android_post,
                "request_id": request_id,
            }

    base_report["observation"] = {
        "ok": exit_code == 0,
        "result": result,
        "old_boot_id": old_boot_id,
        "deadline_seconds": args.max_observe_seconds,
        "elapsed_seconds": round(max(0.0, backend.monotonic() - started), 3),
        "trace": trace,
        "final": final,
        "android_seen": android_seen,
        "android_boot_completed_seen": android_boot_completed_seen,
        "request_id": request_id,
        "adb_server_stopped": adb_stopped,
        "manual_next_step": (
            "若有 PASS 记录最终证据；若超时，停止自动操作，改用已确认的 Wi-Fi/串口管理通道人工判断；"
            "只有设备卡死且常规通道失联时，才按 BROM 救援 SOP 由人工执行 tools/rescue-fix.ps1。"
        ),
    }
    base_report["result"] = result
    _write_result(base_report, args.json, out)
    return exit_code


def _positive_bounded_int(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 1 or parsed > MAX_OBSERVE_SECONDS:
        raise argparse.ArgumentTypeError(
            f"must be between 1 and {MAX_OBSERVE_SECONDS} seconds"
        )
    return parsed


def _positive_interval(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not (0.1 <= parsed <= 60.0):
        raise argparse.ArgumentTypeError("must be between 0.1 and 60 seconds")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "NX302J 默认 OpenWrt / Android 单次启动跨重启验收。默认只读 dry-run；"
            "脚本不会直接写 misc、改槽或标记 Linux 成功。"
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser("inspect", help="只读证据快照与前置合同检查")
    inspect_parser.add_argument(
        "--scenario",
        choices=("default-openwrt", "android-once", "safe-rollback", "all"),
        default="all",
    )
    inspect_parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    inspect_parser.add_argument(
        "--skip-backup-probe",
        action="store_true",
        help="不执行只读 Wi-Fi SSH 备用管理探针",
    )

    arm_parser = subparsers.add_parser("arm", help="准备下一次启动；默认 dry-run")
    arm_parser.add_argument("target", choices=("default-openwrt", "android-once"))
    arm_parser.add_argument("--execute-arm", action="store_true")
    arm_parser.add_argument("--confirm-arm")
    arm_parser.add_argument("--json", action="store_true")

    reboot_parser = subparsers.add_parser(
        "reboot", help="高危受控重启与有界观察；默认 dry-run"
    )
    reboot_parser.add_argument("target", choices=("default-openwrt", "android-once"))
    reboot_parser.add_argument("--execute-reboot", action="store_true")
    reboot_parser.add_argument("--high-risk-confirm")
    reboot_parser.add_argument("--backup-management", choices=("wifi", "serial"))
    reboot_parser.add_argument("--wifi-source-ip")
    reboot_parser.add_argument("--serial-port")
    reboot_parser.add_argument(
        "--max-observe-seconds",
        type=_positive_bounded_int,
        default=DEFAULT_OBSERVE_SECONDS,
    )
    reboot_parser.add_argument("--poll-interval", type=_positive_interval, default=DEFAULT_POLL_SECONDS)
    reboot_parser.add_argument("--json", action="store_true")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    backend: Any | None = None,
    out: TextIO | None = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    commands = {"inspect", "arm", "reboot"}
    if not arguments:
        arguments = ["inspect"]
    elif arguments[0] not in commands and arguments[0] not in ("-h", "--help"):
        arguments.insert(0, "inspect")
    parser = build_parser()
    args = parser.parse_args(arguments)
    runtime = backend or RealBackend()
    stream = out or sys.stdout
    if args.command == "inspect":
        return _inspect_command(args, runtime, stream)
    if args.command == "arm":
        return _arm_command(args, runtime, stream)
    if args.command == "reboot":
        return _reboot_command(args, runtime, stream)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
