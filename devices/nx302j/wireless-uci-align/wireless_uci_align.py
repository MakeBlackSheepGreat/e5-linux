#!/usr/bin/env python3
"""Evaluate NX302J wireless state and render a non-live UCI compatibility view.

This tool consumes a read-only probe text captured by probe-readonly.sh.  It
does not connect to a device, invoke ubus/UCI/iw/hostapd, or modify the live
wireless owner.  Its only writes are explicitly requested local output files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any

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



SCHEMA_PROBE = "nx302j-wireless-uci-align-probe/v1"
SCHEMA_REPORT = "nx302j-wireless-uci-align-report/v1"
SCHEMA_UCI = "NX302J_WIRELESS_UCI_COMPAT_PROJECTION_V1"
SCHEMA_COMPAT_STATUS = "nx302j-wireless-uci-align-network-wireless-compat/v1"
SCHEMA_MANIFEST = "nx302j-wireless-uci-align-manifest/v1"

UPSTREAM_BASELINE = {
    "e5_linux_commit": "e12e6b0e0547cc3f54ddcdc0989f7214f15a9501",
    "firstboot_script": "e5-linux/openwrt/overlay/etc/uci-defaults/91-e5-wireless",
    "hotspot_contract": (
        "e5-linux/openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc"
    ),
    "runtime_consumer": "e5-linux/devices/common/infoscreen/base/api.uc",
}

WIRELESS_SENTINEL_SHA256 = (
    "6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb"
)
LEGACY_WIRELESS_SHA256 = (
    "4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508"
)
UPSTREAM_HOTPLUG_SHA256 = (
    "0f8f0830ce3f7708505596b6b933e6ec6bc1156af26ae890ba4b69ae015abdfb"
)
STANDALONE_HOTPLUG_SHA256 = (
    "d1d67fa040d3fc1d50d00bf4d85edc590ecb1548d72fadf57612136bfcbd9ef7"
)
OWNER_MODULE_SHA256 = (
    "3b016c1156d35af196f72bfb0a257332da7891e49a0d95cd3a1972acd1b41c35"
)
OWNER_MODULE_LEGACY_SHA256 = (
    "8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80"
)
EXPECTED_PHY_PATH = "platform/sprd-marlin3/sprd-marlin3:wlan"
EXPECTED_IFACE = "wlan0"
EXPECTED_BRIDGE = "br-lan"
EXPECTED_RADIO_ALIAS = "radio0"
EXPECTED_IFACE_ALIAS = "default_radio0"

SAFE_HOSTAPD_KEYS = frozenset(
    {
        "interface",
        "driver",
        "ssid",
        "country_code",
        "bridge",
        "hw_mode",
        "channel",
        "ieee80211d",
        "ht_capab",
        "ieee80211n",
        "ieee80211ac",
        "vht_oper_chwidth",
        "vht_oper_centr_freq_seg0_idx",
        "wmm_enabled",
        "auth_algs",
        "wpa",
        "wpa_key_mgmt",
        "wpa_pairwise",
        "rsn_pairwise",
        "ignore_broadcast_ssid",
        "beacon_int",
    }
)

ARTIFACT_NAMES = (
    "report.json",
    "wireless.compat.uci",
    "network-wireless.compat.json",
    "manifest.json",
)


class Refused(Exception):
    """Raised when an output path is unsafe or contains unmanaged files."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _int_value(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip(), 10)
    return None


def _float_value(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _flag(value: Any) -> int:
    parsed = _int_value(value)
    return 1 if parsed == 1 else 0


def parse_probe(text: str) -> dict[str, Any]:
    """Parse the line-oriented read-only probe output."""
    if "\x00" in text:
        raise ValueError("probe contains NUL")
    scalars: dict[str, str] = {}
    sections: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        marker = re.fullmatch(r"=== ([A-Z0-9_]+) ===", raw_line.strip())
        if marker:
            if current is not None:
                sections[current] = "\n".join(lines).strip("\n")
            current = marker.group(1)
            lines = []
            continue
        if current is None:
            if "=" in raw_line and raw_line.strip():
                key, value = raw_line.split("=", 1)
                if re.fullmatch(r"[a-z0-9_]+", key):
                    scalars[key] = value
        else:
            lines.append(raw_line)
    if current is not None:
        sections[current] = "\n".join(lines).strip("\n")
    if scalars.get("schema") != SCHEMA_PROBE:
        raise ValueError("unexpected probe schema")
    return {"scalars": scalars, "sections": sections}


def _parse_json_section(
    sections: dict[str, str], name: str
) -> tuple[dict[str, Any] | None, str | None]:
    raw = sections.get(name, "").strip()
    if not raw:
        return None, "empty"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None, "invalid_json"
    if not isinstance(parsed, dict):
        return None, "not_object"
    return parsed, None


def _strip_uci_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1].replace("\\'", "'").replace('\\"', '"')
    return value


def _parse_uci_lines(raw: str) -> dict[str, dict[str, Any]]:
    sections: dict[str, dict[str, Any]] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if not key.startswith("wireless."):
            continue
        suffix = key[len("wireless.") :]
        if "." not in suffix:
            sections.setdefault(suffix, {"type": "", "options": {}})["type"] = (
                _strip_uci_quotes(value)
            )
            continue
        section, option = suffix.split(".", 1)
        entry = sections.setdefault(section, {"type": "", "options": {}})
        entry["options"][option] = _strip_uci_quotes(value)
    return sections


def _parse_key_values(raw: str, whitelist: frozenset[str] | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if whitelist is not None and key not in whitelist:
            continue
        values[key] = value.strip()
    return values


def _parse_iw_info(raw: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "interface": None,
        "ssid": None,
        "type": None,
        "wiphy": None,
        "channel": None,
        "freq": None,
        "width_mhz": None,
        "center1": None,
    }
    for line in raw.splitlines():
        text = line.strip()
        match = re.fullmatch(r"Interface\s+(\S+)", text)
        if match:
            info["interface"] = match.group(1)
            continue
        if text.startswith("ssid "):
            info["ssid"] = text[len("ssid ") :]
            continue
        match = re.fullmatch(r"type\s+(\S+)", text)
        if match:
            info["type"] = match.group(1)
            continue
        match = re.fullmatch(r"wiphy\s+([0-9]+)", text)
        if match:
            info["wiphy"] = int(match.group(1))
            continue
        match = re.search(
            r"channel\s+([0-9]+)\s+\(([0-9]+)\s+MHz\),\s+width:\s+([0-9]+)\s+MHz"
            r"(?:,\s+center1:\s+([0-9]+)\s+MHz)?",
            text,
        )
        if match:
            info["channel"] = int(match.group(1))
            info["freq"] = int(match.group(2))
            info["width_mhz"] = int(match.group(3))
            info["center1"] = int(match.group(4)) if match.group(4) else None
    return info


def _parse_flat_uci_subset(raw: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = _strip_uci_quotes(value)
    return values


def _valid_ssid(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 32:
        return None
    if value != value.strip() or re.search(r"[\x00-\x1f\x7f]", value):
        return None
    return value


def _derive_encryption(cfg: dict[str, str]) -> str | None:
    wpa = cfg.get("wpa", "")
    key_mgmt = cfg.get("wpa_key_mgmt", "").split()
    rsn_pairwise = cfg.get("rsn_pairwise", "").split()
    if wpa == "2" and "WPA-PSK" in key_mgmt and "CCMP" in rsn_pairwise:
        return "psk2+ccmp"
    if (not wpa or wpa == "0") and "1" in cfg.get("auth_algs", "").split():
        if not key_mgmt:
            return "none"
    return None


def _derive_band_and_mode(cfg: dict[str, str], iw: dict[str, Any]) -> tuple[list[str], list[str]]:
    bands: list[str] = []
    modes: list[str] = []
    hw_mode = cfg.get("hw_mode")
    if hw_mode == "a":
        bands.append("5g")
    elif hw_mode in ("b", "g"):
        bands.append("2g")
    elif hw_mode and re.fullmatch(r"[0-9]+", hw_mode):
        modes.append(hw_mode)
    if iw.get("freq") is not None:
        freq = int(iw["freq"])
        if freq >= 5000:
            bands.append("5g")
        elif 2400 <= freq < 2500:
            bands.append("2g")
    if iw.get("channel") is not None:
        channel = int(iw["channel"])
        bands.append("5g" if channel > 14 else "2g")
        if channel <= 14:
            modes.append("g" if channel > 0 else "a")
        else:
            modes.append("a")
    return bands, modes


def _derive_htmode(cfg: dict[str, str], iw: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    ac = cfg.get("ieee80211ac") == "1"
    n = cfg.get("ieee80211n") == "1"
    if ac and cfg.get("vht_oper_chwidth") == "1":
        candidates.append("VHT80")
    elif n:
        if "HT40" in cfg.get("ht_capab", ""):
            candidates.append("HT40")
        else:
            candidates.append("HT20")
    width = iw.get("width_mhz")
    if width == 80:
        candidates.append("VHT80")
    elif width == 40:
        candidates.append("VHT40" if ac else "HT40")
    elif width == 20:
        candidates.append("VHT20" if ac else "HT20")
    return candidates


def _dedupe(items: list[str]) -> list[str]:
    output: list[str] = []
    for item in items:
        if item and item not in output:
            output.append(item)
    return output


def evaluate_sample(sample: dict[str, Any]) -> dict[str, Any]:
    scalars: dict[str, str] = sample["scalars"]
    sections: dict[str, str] = sample["sections"]

    blockers: list[str] = []
    warnings: list[str] = []

    def block(code: str) -> None:
        if code not in blockers:
            blockers.append(code)

    def warn(code: str) -> None:
        if code not in warnings:
            warnings.append(code)

    profile = scalars.get("profile", "")
    if profile != "nx302j":
        block("profile_mismatch_or_missing")

    wifi_config_sha = scalars.get("wifi_config_sha256", "")
    if wifi_config_sha == WIRELESS_SENTINEL_SHA256:
        wireless_state = "standalone-sentinel"
    elif wifi_config_sha == LEGACY_WIRELESS_SHA256:
        wireless_state = "legacy-disabled-only"
        block("legacy_wireless_template_detected")
    elif _flag(scalars.get("wifi_config_present")) == 0:
        wireless_state = "missing"
        block("wireless_config_missing")
    else:
        wireless_state = "other"
        block("wireless_sentinel_mismatch")

    hotplug_sha = scalars.get("hotplug_guard_sha256", "")
    if hotplug_sha == STANDALONE_HOTPLUG_SHA256:
        hotplug_state = "standalone-guard"
    elif hotplug_sha == UPSTREAM_HOTPLUG_SHA256:
        hotplug_state = "upstream-retry"
        block("netifd_retry_guard_missing")
    else:
        hotplug_state = "missing-or-other"
        block("hotplug_guard_missing_or_changed")

    standalone_complete = (
        scalars.get("standalone_copy_sha256", "") == WIRELESS_SENTINEL_SHA256
        and scalars.get("legacy_wireless_sha256", "") == LEGACY_WIRELESS_SHA256
        and scalars.get("legacy_hotplug_sha256", "") == UPSTREAM_HOTPLUG_SHA256
    )
    if not standalone_complete:
        block("standalone_isolation_backup_incomplete_or_changed")

    owner_module_ok = scalars.get("owner_module_sha256", "") in (
        OWNER_MODULE_SHA256,
        OWNER_MODULE_LEGACY_SHA256,
    )
    if not owner_module_ok:
        block("owner_module_missing_or_hash_mismatch")
    if _flag(scalars.get("owner_service_present")) == 0:
        block("owner_service_missing_or_not_executable")
    if _flag(scalars.get("owner_supervisor_present")) == 0:
        block("owner_supervisor_missing_or_not_executable")

    board_wlan_claim = _flag(scalars.get("board_wlan_claim"))
    if board_wlan_claim:
        warn("board_wlan_claim_present_blocks_real_uci_installation")
    if _flag(scalars.get("firstboot_hazard")):
        block("upstream_firstboot_wireless_hazard")
    if _flag(scalars.get("network_manager_hotspot_present")):
        block("networkmanager_hotspot_conflict")

    uci_sections = _parse_uci_lines(sections.get("UCI_WIRELESS", ""))
    if uci_sections:
        block("raw_uci_wireless_sections_present")
    raw_wifi_devices = sorted(
        name for name, item in uci_sections.items() if item.get("type") == "wifi-device"
    )
    raw_wifi_ifaces = sorted(
        name for name, item in uci_sections.items() if item.get("type") == "wifi-iface"
    )

    netifd_status, netifd_error = _parse_json_section(
        sections, "UBUS_NETWORK_WIRELESS_STATUS"
    )
    if netifd_error is not None or netifd_status is None:
        block("network_wireless_status_unavailable")
        netifd_status = {}
    elif netifd_status:
        block("network_wireless_status_nonempty")
    raw_standard_uci_aligned = bool(
        raw_wifi_devices
        and raw_wifi_ifaces
        and isinstance(netifd_status, dict)
        and bool(netifd_status)
        and not netifd_error
    )

    hostapd_status, hostapd_error = _parse_json_section(
        sections, "UBUS_HOSTAPD_WLAN0_STATUS"
    )
    hostapd_status_present = bool(
        _flag(scalars.get("hostapd_object_present"))
        and hostapd_status
        and not hostapd_error
    )
    if not hostapd_status_present:
        block("hostapd_wlan0_status_unavailable")
        hostapd_status = {}

    hostapd_objects = [
        item for item in scalars.get("hostapd_objects", "").split() if item
    ]
    if hostapd_objects and hostapd_objects != ["hostapd.wlan0"]:
        block("unexpected_hostapd_object_set")
    if _flag(scalars.get("hostapd_process_count")) != 1:
        block("hostapd_process_count_not_one")
    if _flag(scalars.get("hostapd_managed_process_count")) != 1:
        block("hostapd_managed_process_not_unique")
    if hostapd_status.get("status") != "ENABLED":
        block("hostapd_hotspot_not_enabled")

    if _flag(scalars.get("netifd_teardown_log_count")):
        block("netifd_teardown_log_observed")

    cfg = _parse_key_values(
        sections.get("HOSTAPD_CONFIG_WHITELIST", ""), SAFE_HOSTAPD_KEYS
    )
    iw = _parse_iw_info(sections.get("IW_DEV_WLAN0_INFO", ""))
    uci_network = _parse_flat_uci_subset(sections.get("UCI_NETWORK_SUBSET", ""))
    uci_dhcp = _parse_flat_uci_subset(sections.get("UCI_DHCP_SUBSET", ""))

    brlan_sections = []
    for key, value in uci_network.items():
        match = re.fullmatch(r"network\.(@device\[[0-9]+\])\.name", key)
        if match and value == EXPECTED_BRIDGE:
            brlan_sections.append(match.group(1))
    brlan_configured = bool(
        any(
            uci_network.get(f"network.{section}.type") == "bridge"
            for section in brlan_sections
        )
        and uci_network.get("network.lan.device") == EXPECTED_BRIDGE
    )
    if not brlan_configured:
        block("network_lan_bridge_mapping_unverified")

    bridge_member = _flag(scalars.get("bridge_member")) == 1
    wlan_master = scalars.get("wlan0_master", "")
    wlan_operstate = scalars.get("wlan0_operstate", "")
    cfg_bridge = cfg.get("bridge") == EXPECTED_BRIDGE
    if not (
        _flag(scalars.get("wlan0_present"))
        and bridge_member
        and wlan_master == EXPECTED_BRIDGE
        and wlan_operstate == "up"
        and cfg_bridge
    ):
        block("wlan0_bridge_path_not_verified")

    dnsmasq_count = _int_value(scalars.get("dnsmasq_process_count")) or 0
    lease_file_present = _flag(scalars.get("dhcp_lease_file_present")) == 1
    lease_count = _int_value(scalars.get("dhcp_lease_count")) or 0
    dhcp_lan_interface = uci_dhcp.get("dhcp.lan.interface", "")
    dhcp_lan_dhcpv4 = uci_dhcp.get("dhcp.lan.dhcpv4", "")
    if dnsmasq_count < 1:
        block("dhcp_dnsmasq_not_running")
    if dhcp_lan_interface != "lan" or dhcp_lan_dhcpv4 != "server":
        block("dhcp_lan_mapping_unverified")
    if not lease_file_present:
        warn("dhcp_lease_file_absent")

    ssid_candidates = []
    for value in (hostapd_status.get("ssid"), cfg.get("ssid"), iw.get("ssid")):
        if isinstance(value, str) and value:
            ssid_candidates.append(value)
    ssid_unique = _dedupe(ssid_candidates)
    ssid = None
    if not ssid_unique:
        block("ssid_evidence_unavailable")
    elif len(ssid_unique) != 1:
        block("ssid_evidence_conflict")
    else:
        ssid = _valid_ssid(ssid_unique[0])
        if ssid is None:
            block("ssid_invalid")

    channel_candidates: list[int] = []
    for value in (
        hostapd_status.get("channel"),
        cfg.get("channel"),
        iw.get("channel"),
    ):
        parsed = _int_value(value)
        if parsed is not None and parsed > 0:
            channel_candidates.append(parsed)
    channel_unique = sorted(set(channel_candidates))
    channel = channel_unique[0] if len(channel_unique) == 1 else None
    if channel is None:
        block(
            "channel_evidence_conflict"
            if len(channel_unique) > 1
            else "channel_evidence_unavailable"
        )

    freq_candidates: list[int] = []
    for value in (hostapd_status.get("freq"), iw.get("freq")):
        parsed = _int_value(value)
        if parsed is not None and parsed > 0:
            freq_candidates.append(parsed)
    freq_unique = sorted(set(freq_candidates))
    freq = freq_unique[0] if len(freq_unique) == 1 else None
    if freq is None:
        block(
            "frequency_evidence_conflict"
            if len(freq_unique) > 1
            else "frequency_evidence_unavailable"
        )

    band_candidates, mode_candidates = _derive_band_and_mode(cfg, iw)
    band_unique = _dedupe(band_candidates)
    band = band_unique[0] if len(band_unique) == 1 else None
    if band is None:
        block("band_evidence_conflict" if len(band_unique) > 1 else "band_evidence_unavailable")

    htmode_candidates = _dedupe(_derive_htmode(cfg, iw))
    htmode = htmode_candidates[0] if len(htmode_candidates) == 1 else None
    if htmode is None:
        block(
            "htmode_evidence_conflict"
            if len(htmode_candidates) > 1
            else "htmode_evidence_unavailable"
        )

    country_candidates = []
    cfg_country = cfg.get("country_code", "").strip().upper()
    if re.fullmatch(r"[A-Z]{2}", cfg_country):
        country_candidates.append(cfg_country)
    iw_country = scalars.get("iw_reg_country", "").strip().upper()
    if re.fullmatch(r"[A-Z]{2}", iw_country):
        country_candidates.append(iw_country)
    country_unique = _dedupe(country_candidates)
    country = country_unique[0] if len(country_unique) == 1 else None
    if country is None:
        block(
            "country_evidence_conflict"
            if len(country_unique) > 1
            else "country_evidence_unavailable"
        )

    encryption = _derive_encryption(cfg)
    if encryption is None:
        block("encryption_not_projectable")

    driver_candidates = [
        value
        for value in (hostapd_status.get("driver"), cfg.get("driver"))
        if isinstance(value, str) and value
    ]
    driver_unique = _dedupe(driver_candidates)
    driver = driver_unique[0] if len(driver_unique) == 1 else None
    if driver is None:
        block(
            "hostapd_driver_evidence_conflict"
            if len(driver_unique) > 1
            else "hostapd_driver_evidence_unavailable"
        )
    elif driver != "nl80211":
        warn("hostapd_driver_not_nl80211")

    phy = hostapd_status.get("phy")
    if not isinstance(phy, str) or not phy:
        phy = "phy0" if _flag(scalars.get("phy0_present")) else None
    if phy != "phy0":
        block("hostapd_phy_not_verified")

    phy0_path = scalars.get("phy0_path", "")
    if not phy0_path:
        block("phy0_sysfs_path_unverified")
    elif phy0_path != EXPECTED_PHY_PATH:
        warn("phy0_sysfs_path_differs_from_upstream_board_expectation")

    iw_interface = iw.get("interface")
    iw_type = iw.get("type")
    if iw_interface != EXPECTED_IFACE or iw_type != "AP":
        block("iw_wlan0_not_live_ap")

    if cfg.get("interface") not in (None, "", EXPECTED_IFACE):
        block("hostapd_config_interface_mismatch")

    if profile == "nx302j" and _flag(scalars.get("ubus_available")):
        hardware_verified = scalars.get("probe_root") == "live"
    else:
        hardware_verified = False

    fields_complete = bool(
        hostapd_status_present
        and ssid
        and channel
        and band
        and htmode
        and country
        and encryption
        and driver
        and phy == "phy0"
        and phy0_path
        and iw_interface == EXPECTED_IFACE
        and iw_type == "AP"
    )

    blockers = sorted(set(blockers))
    warnings = sorted(set(warnings))
    safe_to_project = bool(not blockers and fields_complete)
    status = "ready_for_projection" if safe_to_project else "blocked"

    raw_uci_empty = not uci_sections and _flag(
        scalars.get("wifi_config_section_count")
    ) == 0
    netifd_empty = netifd_status == {}
    owner_healthy = bool(
        hostapd_status_present
        and hostapd_status.get("status") == "ENABLED"
        and _flag(scalars.get("hostapd_process_count")) == 1
        and _flag(scalars.get("hostapd_managed_process_count")) == 1
        and owner_module_ok
        and hotplug_state == "standalone-guard"
        and wireless_state == "standalone-sentinel"
        and _flag(scalars.get("netifd_teardown_log_count")) == 0
        and _flag(scalars.get("bridge_member")) == 1
    )

    projection = {
        "mode": "non_live_compatibility_projection",
        "installable_uci": False,
        "live_uci_sections": False,
        "authority": "hostapd.wlan0",
        "manager": "nx-e5",
        "synthetic_aliases": {
            "radio_section": EXPECTED_RADIO_ALIAS,
            "iface_section": EXPECTED_IFACE_ALIAS,
        },
        "available": fields_complete and not blockers,
        "enabled": hostapd_status.get("status") == "ENABLED",
        "ssid": ssid,
        "radio": {
            "band": band,
            "channel": str(channel) if channel is not None else None,
            "channel_number": channel,
            "freq_mhz": freq,
            "htmode": htmode,
            "country": country,
            "disabled": "0" if hostapd_status.get("status") == "ENABLED" else "1",
            "path_observed": phy0_path or None,
            "phy": phy,
            "driver": driver,
            "sysfs_wlan_driver": scalars.get("sysfs_wlan_driver") or None,
            "wiphy": iw.get("wiphy"),
            "width_mhz": iw.get("width_mhz"),
            "center1_mhz": iw.get("center1"),
            "uci_type": None,
            "uci_type_emitted": False,
            "cell_density": None,
            "cell_density_emitted": False,
        },
        "interface": {
            "device": EXPECTED_RADIO_ALIAS,
            "device_is_synthetic_alias": True,
            "mode": "ap" if iw_type == "AP" else None,
            "ifname": EXPECTED_IFACE,
            "network": "lan" if brlan_configured and bridge_member and cfg_bridge else None,
            "network_is_derived_from_bridge": True,
            "ssid": ssid,
            "encryption": encryption,
            "disabled": "0" if hostapd_status.get("status") == "ENABLED" else "1",
            "key_emitted": False,
            "uapsd": None,
            "uapsd_emitted": False,
            "wps_pushbutton": None,
            "wps_pushbutton_emitted": False,
        },
        "bridge": {
            "bridge_name": EXPECTED_BRIDGE,
            "wlan0_member": bridge_member,
            "wlan0_master": wlan_master or None,
            "wlan0_operstate": wlan_operstate or None,
            "brlan_members": [
                item for item in scalars.get("brlan_members", "").split() if item
            ],
            "network_lan_device": uci_network.get("network.lan.device"),
            "hostapd_bridge": cfg.get("bridge"),
            "network_lan_configured": brlan_configured,
        },
        "dhcp": {
            "dnsmasq_processes": dnsmasq_count,
            "lease_file_present": lease_file_present,
            "lease_count": lease_count,
            "lan_interface": dhcp_lan_interface or None,
            "lan_dhcpv4": dhcp_lan_dhcpv4 or None,
            "lease_file": uci_dhcp.get("dhcp.@dnsmasq[0].leasefile"),
        },
        "evidence_conflicts": sorted(
            code
            for code in blockers
            if code.endswith("_conflict") or code.endswith("_mismatch")
        ),
        "cannot_masquerade": [
            (
                "radio0/default_radio0 are compatibility aliases only; "
                "/etc/config/wireless has no live wifi-device or wifi-iface section."
            ),
            (
                "No UCI type=mac80211 field is emitted: the live evidence is "
                "hostapd driver=nl80211 and sysfs driver="
                + (scalars.get("sysfs_wlan_driver") or "unknown")
                + "; the wifi-scripts driver type is not validated."
            ),
            (
                "cell_density, uapsd and wps_pushbutton are omitted because the "
                "standalone hostapd owner does not expose them as verified state."
            ),
            (
                "The Wi-Fi key is omitted. It remains owned by the independent "
                "hostapd configuration and is never copied into compatibility files."
            ),
            (
                "network=lan is derived from wlan0 membership in br-lan plus "
                "hostapd bridge=br-lan; it does not mean netifd owns wlan0."
            ),
            (
                "ubus network.wireless status remains the live netifd object and "
                "is empty. The compatibility status map is separate data and must "
                "never be registered under or returned by network.wireless."
            ),
            (
                "uci commit wireless, wifi reload, wifi config and "
                "ubus call network.wireless retry are unsupported write paths."
            ),
            (
                "Arbitrary radios, STA/mesh modes, multiple BSSes and write-back "
                "to /etc/config/wireless are outside this compatibility projection."
            ),
        ],
        "safe_bridge": {
            "candidate_module": "nx_wireless_uci_bridge.uc",
            "read_only": True,
            "registers_ubus_object": False,
            "replaces_network_wireless": False,
            "caller_opt_in_required": True,
            "status_root_alias": EXPECTED_RADIO_ALIAS,
            "iface_section_alias": EXPECTED_IFACE_ALIAS,
            "write_operations": [],
        },
    }

    comparison = [
        {
            "field": "wireless.radio0",
            "upstream": "wifi-device 'radio0'",
            "nx302j_raw": "absent" if raw_uci_empty else "present",
            "nx302j_projection": "wifi-device 'radio0' (non-live synthetic alias)",
            "alignment": "compatibility_projection_only",
        },
        {
            "field": "wireless.radio0.type",
            "upstream": "mac80211",
            "nx302j_raw": "absent",
            "nx302j_projection": "not emitted",
            "alignment": "not_masqueraded",
            "note": (
                "Observed hostapd driver="
                + (driver or "unknown")
                + ", sysfs driver="
                + (scalars.get("sysfs_wlan_driver") or "unknown")
                + "; no UCI wifi-scripts driver type was verified."
            ),
        },
        {
            "field": "wireless.radio0.path",
            "upstream": "driver/board generated; NX302J board path is "
            + EXPECTED_PHY_PATH,
            "nx302j_raw": "absent",
            "nx302j_projection": phy0_path or "not emitted",
            "alignment": (
                "aligned_from_sysfs_evidence"
                if phy0_path == EXPECTED_PHY_PATH
                else "unverified_or_differs"
            ),
        },
        {
            "field": "wireless.radio0.band",
            "upstream": "5g",
            "nx302j_raw": "absent",
            "nx302j_projection": band,
            "alignment": "aligned_in_projection" if band == "5g" else "differs_or_unverified",
        },
        {
            "field": "wireless.radio0.channel",
            "upstream": "149 (E5_WIFI_CHANNEL default; configurable)",
            "nx302j_raw": "absent",
            "nx302j_projection": str(channel) if channel is not None else None,
            "alignment": "value_differs_preserve_runtime" if channel == 36 else "check",
            "note": "Projection records live NX302J channel 36; it does not force upstream default 149.",
        },
        {
            "field": "wireless.radio0.htmode",
            "upstream": "VHT80",
            "nx302j_raw": "absent",
            "nx302j_projection": htmode,
            "alignment": "aligned_in_projection" if htmode == "VHT80" else "differs_or_unverified",
        },
        {
            "field": "wireless.radio0.country",
            "upstream": "CN",
            "nx302j_raw": "absent",
            "nx302j_projection": country,
            "alignment": "aligned_in_projection" if country == "CN" else "differs_or_unverified",
        },
        {
            "field": "wireless.radio0.cell_density",
            "upstream": "0",
            "nx302j_raw": "absent",
            "nx302j_projection": "not emitted",
            "alignment": "not_masqueraded",
        },
        {
            "field": "wireless.radio0.disabled",
            "upstream": "0 when secured AP enabled",
            "nx302j_raw": "absent",
            "nx302j_projection": projection["radio"]["disabled"],
            "alignment": "aligned_in_projection"
            if hostapd_status.get("status") == "ENABLED"
            else "differs_or_unverified",
        },
        {
            "field": "wireless.default_radio0",
            "upstream": "wifi-iface 'default_radio0'",
            "nx302j_raw": "absent" if raw_uci_empty else "present",
            "nx302j_projection": "wifi-iface 'default_radio0' (non-live synthetic alias)",
            "alignment": "compatibility_projection_only",
        },
        {
            "field": "wireless.default_radio0.device",
            "upstream": "radio0",
            "nx302j_raw": "absent",
            "nx302j_projection": EXPECTED_RADIO_ALIAS,
            "alignment": "synthetic_alias_only",
        },
        {
            "field": "wireless.default_radio0.mode",
            "upstream": "ap",
            "nx302j_raw": "absent",
            "nx302j_projection": projection["interface"]["mode"],
            "alignment": "aligned_in_projection" if iw_type == "AP" else "differs_or_unverified",
        },
        {
            "field": "wireless.default_radio0.ifname",
            "upstream": "wlan0",
            "nx302j_raw": "absent",
            "nx302j_projection": EXPECTED_IFACE,
            "alignment": "aligned_from_iw_and_hostapd" if iw_interface == EXPECTED_IFACE else "differs_or_unverified",
        },
        {
            "field": "wireless.default_radio0.network",
            "upstream": "lan",
            "nx302j_raw": "absent",
            "nx302j_projection": projection["interface"]["network"],
            "alignment": "derived_from_bridge_evidence"
            if projection["interface"]["network"] == "lan"
            else "unverified",
        },
        {
            "field": "wireless.default_radio0.ssid",
            "upstream": "configured SSID",
            "nx302j_raw": "absent",
            "nx302j_projection": ssid,
            "alignment": "aligned_from_hostapd_iw_config" if ssid else "unverified",
        },
        {
            "field": "wireless.default_radio0.encryption",
            "upstream": "psk2+ccmp",
            "nx302j_raw": "absent",
            "nx302j_projection": encryption,
            "alignment": "derived_from_wpa2_psk_ccmp"
            if encryption == "psk2+ccmp"
            else "differs_or_unverified",
        },
        {
            "field": "wireless.default_radio0.key",
            "upstream": "present when secured",
            "nx302j_raw": "absent",
            "nx302j_projection": "intentionally omitted",
            "alignment": "kept_by_owner_never_copied",
        },
        {
            "field": "wireless.default_radio0.uapsd",
            "upstream": "0",
            "nx302j_raw": "absent",
            "nx302j_projection": "not emitted",
            "alignment": "not_masqueraded",
        },
        {
            "field": "wireless.default_radio0.wps_pushbutton",
            "upstream": "0",
            "nx302j_raw": "absent",
            "nx302j_projection": "not emitted",
            "alignment": "not_masqueraded",
        },
        {
            "field": "ubus network.wireless status",
            "upstream": "radio0 up/pending/interfaces[] supplied by netifd",
            "nx302j_raw": "{}" if netifd_empty else "nonempty",
            "nx302j_projection": "separate synthetic compatibility map; not an ubus response",
            "alignment": "not_aligned_raw",
        },
        {
            "field": "hotspot UCI write API",
            "upstream": "uci commit wireless + wifi reload",
            "nx302j_raw": "not owned by UCI",
            "nx302j_projection": "write operations unsupported",
            "alignment": "unsupported_to_protect_single_owner",
        },
    ]

    report = {
        "schema": SCHEMA_REPORT,
        "probe_schema": scalars.get("schema"),
        "upstream_reference": UPSTREAM_BASELINE,
        "hardware_verified": hardware_verified,
        "captured_at_utc": scalars.get("captured_at_utc") or None,
        "probe_root": scalars.get("probe_root"),
        "status": status,
        "safe_to_project": safe_to_project,
        "raw_standard_uci_aligned": raw_standard_uci_aligned,
        "raw_standard_uci_alignment_reason": (
            "The live sample already contains netifd-owned UCI wireless sections."
            if raw_standard_uci_aligned
            else (
                "NX302J intentionally keeps uci wireless empty and the independent "
                "hostapd.wlan0 owner active; raw UCI/netifd wireless state differs "
                "from changxing60. Only this explicitly non-live compatibility "
                "projection is structurally aligned."
            )
        ),
        "observed": {
            "profile": profile or None,
            "kernel": scalars.get("kernel") or None,
            "boot_id": scalars.get("boot_id") or None,
            "uptime_seconds": _float_value(scalars.get("uptime_seconds")),
            "uci_available": _flag(scalars.get("uci_available")) == 1,
            "ubus_available": _flag(scalars.get("ubus_available")) == 1,
            "raw_uci_wireless": {
                "empty": raw_uci_empty,
                "config_present": _flag(scalars.get("wifi_config_present")) == 1,
                "config_size": _int_value(scalars.get("wifi_config_size")),
                "config_section_count": _int_value(
                    scalars.get("wifi_config_section_count")
                )
                or 0,
                "config_sha256": wifi_config_sha or None,
                "wireless_config_state": wireless_state,
                "sections": sorted(uci_sections),
                "wifi_devices": raw_wifi_devices,
                "wifi_ifaces": raw_wifi_ifaces,
                "pending_changes": bool(
                    sections.get("UCI_WIRELESS_CHANGES", "").strip()
                ),
            },
            "raw_network_wireless": {
                "object_present": _flag(
                    scalars.get("network_wireless_object_present")
                )
                == 1,
                "empty": netifd_empty,
                "radio_keys": sorted(netifd_status) if not netifd_error else [],
            },
            "ownership": {
                "selected": "standalone-hostapd-wlan0",
                "owner_module_sha256_ok": owner_module_ok,
                "owner_service_present": _flag(
                    scalars.get("owner_service_present")
                )
                == 1,
                "owner_supervisor_present": _flag(
                    scalars.get("owner_supervisor_present")
                )
                == 1,
                "hotplug_state": hotplug_state,
                "standalone_state_complete": standalone_complete,
                "board_wlan_claim_present": bool(board_wlan_claim),
                "firstboot_hazard": bool(_flag(scalars.get("firstboot_hazard"))),
                "network_manager_hotspot_present": bool(
                    _flag(scalars.get("network_manager_hotspot_present"))
                ),
                "netifd_may_own_wlan0": False,
                "healthy": owner_healthy,
            },
            "hostapd": {
                "object_present": hostapd_status_present,
                "objects": hostapd_objects,
                "status": hostapd_status.get("status"),
                "driver": hostapd_status.get("driver") or cfg.get("driver"),
                "phy": hostapd_status.get("phy"),
                "ssid": ssid,
                "channel": channel,
                "freq_mhz": freq,
                "process_count": _int_value(scalars.get("hostapd_process_count"))
                or 0,
                "managed_process_count": _int_value(
                    scalars.get("hostapd_managed_process_count")
                )
                or 0,
                "runtime_config_sha256": scalars.get("runtime_hostapd_sha256") or None,
                "persistent_config_sha256": scalars.get(
                    "persistent_hotspot_sha256"
                )
                or None,
                "security": {
                    "wpa": cfg.get("wpa"),
                    "wpa_key_mgmt": cfg.get("wpa_key_mgmt"),
                    "rsn_pairwise": cfg.get("rsn_pairwise"),
                    "derived_uci_encryption": encryption,
                },
                "config_evidence": {
                    "interface": cfg.get("interface"),
                    "bridge": cfg.get("bridge"),
                    "hw_mode": cfg.get("hw_mode"),
                    "channel": cfg.get("channel"),
                    "country_code": cfg.get("country_code"),
                    "ht_capab": cfg.get("ht_capab"),
                    "ieee80211n": cfg.get("ieee80211n"),
                    "ieee80211ac": cfg.get("ieee80211ac"),
                    "vht_oper_chwidth": cfg.get("vht_oper_chwidth"),
                    "vht_oper_centr_freq_seg0_idx": cfg.get(
                        "vht_oper_centr_freq_seg0_idx"
                    ),
                    "wmm_enabled": cfg.get("wmm_enabled"),
                },
            },
            "iw": {
                **iw,
                "reg_country": iw_country or None,
                "wiphy_present": bool(_flag(scalars.get("phy0_present"))),
                "phy0_path": phy0_path or None,
                "sysfs_wlan_driver": scalars.get("sysfs_wlan_driver") or None,
            },
            "bridge": projection["bridge"],
            "dhcp": projection["dhcp"],
            "netifd_teardown_log_count": _int_value(
                scalars.get("netifd_teardown_log_count")
            )
            or 0,
            "nxhotspot_object_present": _flag(
                scalars.get("nxhotspot_object_present")
            )
            == 1,
        },
        "safety": {
            "projection_safe": safe_to_project,
            "real_uci_installation_allowed": False,
            "real_uci_installation_blockers": _dedupe(
                [
                    "independent hostapd.wlan0 owner must remain sole phy0 owner",
                    "board.json wlan claim present" if board_wlan_claim else "",
                    "raw UCI AP would let netifd/wifi-scripts claim phy0",
                    "wifi reload/config and network.wireless retry are forbidden",
                ]
            ),
            "hardware_write_authorized": False,
            "hardware_write_performed": False,
            "wlan_module_actions_performed": False,
            "blockers": blockers,
            "warnings": warnings,
        },
        "projection": projection,
        "comparison": comparison,
    }
    return report


def _uci_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def render_uci_projection(report: dict[str, Any]) -> bytes:
    p = report["projection"]
    radio = p["radio"]
    iface = p["interface"]
    lines = [
        "# " + SCHEMA_UCI,
        "# NON-LIVE COMPATIBILITY PROJECTION. DO NOT INSTALL OR COMMIT.",
        "# This file is not /etc/config/wireless input for netifd or wifi-scripts.",
        "# Sole runtime owner remains hostapd.wlan0 through the NX302J owner.",
        "# radio0 and default_radio0 below are synthetic compatibility aliases.",
        "# Unsupported write paths: uci commit wireless, wifi reload, wifi config,",
        "# ubus call network.wireless retry.",
        "# The Wi-Fi key is intentionally omitted; it stays in the owner config.",
        "",
        "config wifi-device 'radio0'",
        "# Synthetic alias for observed phy0; no live wifi-device section exists.",
        "\toption path " + _uci_quote(radio["path_observed"]),
        "\toption band " + _uci_quote(radio["band"]),
        "\toption channel " + _uci_quote(radio["channel"]),
        "\toption htmode " + _uci_quote(radio["htmode"]),
        "\toption country " + _uci_quote(radio["country"]),
        "\toption disabled " + _uci_quote(radio["disabled"]),
        "# NOT PROJECTED: type (hostapd driver="
        + str(radio["driver"])
        + "; sysfs driver="
        + str(radio["sysfs_wlan_driver"] or "unknown")
        + "; UCI type=mac80211 is not asserted).",
        "# NOT PROJECTED: cell_density (not exposed by standalone hostapd evidence).",
        "",
        "config wifi-iface 'default_radio0'",
        "# Synthetic alias; the independent owner has no live wifi-iface section.",
        "\toption device 'radio0'",
        "\toption mode 'ap'",
        "\toption ifname 'wlan0'",
        "\toption network 'lan'",
        "\toption ssid " + _uci_quote(iface["ssid"]),
        "\toption encryption " + _uci_quote(iface["encryption"]),
        "\toption disabled " + _uci_quote(iface["disabled"]),
        "# network=lan is derived from wlan0 membership in br-lan and hostapd bridge=br-lan.",
        "# NOT PROJECTED: key (owned only by hostapd.wlan0; never copied).",
        "# NOT PROJECTED: uapsd, wps_pushbutton (not verified in the standalone owner).",
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def render_network_wireless_compat(report: dict[str, Any]) -> bytes:
    p = report["projection"]
    radio = p["radio"]
    iface = p["interface"]
    enabled = p["enabled"] is True
    interfaces = []
    if enabled and p["interface"]["network"] == "lan":
        interfaces.append(
            {
                "section": EXPECTED_IFACE_ALIAS,
                "ifname": EXPECTED_IFACE,
                "up": True,
                "config": {
                    "mode": "ap",
                    "device": EXPECTED_RADIO_ALIAS,
                    "network": "lan",
                    "ssid": iface["ssid"],
                    "encryption": iface["encryption"],
                    "disabled": "0",
                },
            }
        )
    status = {
        EXPECTED_RADIO_ALIAS: {
            "up": enabled,
            "pending": False,
            "autostart": True,
            "disabled": not enabled,
            "retry_setup_failed": False,
            "errors": [],
            "synthetic": True,
            "not_netifd": True,
            "owner": "hostapd.wlan0",
            "config": {
                "band": radio["band"],
                "channel": radio["channel"],
                "htmode": radio["htmode"],
                "country": radio["country"],
                "disabled": radio["disabled"],
            },
            "interfaces": interfaces,
        }
    }
    document = {
        "schema": SCHEMA_COMPAT_STATUS,
        "synthetic": True,
        "not_netifd": True,
        "installable_as_ubus_response": False,
        "owner": "hostapd.wlan0",
        "reason": (
            "Read-only compatibility view. The real network.wireless status "
            "remains an empty netifd object and must not be replaced."
        ),
        "status": status,
        "cannot_masquerade": p["cannot_masquerade"],
    }
    return _json_bytes(document)


def build_artifacts(report: dict[str, Any]) -> dict[str, bytes]:
    uci = render_uci_projection(report)
    compat_status = render_network_wireless_compat(report)
    manifest = {
        "schema": SCHEMA_MANIFEST,
        "source_report_schema": report["schema"],
        "hardware_verified": report["hardware_verified"],
        "status": report["status"],
        "real_uci_installation_allowed": False,
        "files": [
            {
                "path": "wireless.compat.uci",
                "role": "non-live-uci-compatibility-projection",
                "sha256": sha256_bytes(uci),
                "size": len(uci),
                "mode": "0644",
            },
            {
                "path": "network-wireless.compat.json",
                "role": "synthetic-network-wireless-status",
                "sha256": sha256_bytes(compat_status),
                "size": len(compat_status),
                "mode": "0644",
            },
        ],
    }
    return {
        "report.json": _json_bytes(report),
        "wireless.compat.uci": uci,
        "network-wireless.compat.json": compat_status,
        "manifest.json": _json_bytes(manifest),
    }


def _unsafe_output_reason(output: Path) -> str | None:
    resolved = output.resolve(strict=False)
    if resolved == Path(resolved.anchor):
        return "refusing filesystem root output"
    normalized = str(PurePosixPath(str(resolved).replace("\\", "/"))).lower()
    lowered = str(resolved).replace("\\", "/").lower()
    if re.search(
        r"^(?:[a-z]:)?/(etc|usr|bin|sbin|lib|sys|proc|run|dev)(?:/|$)", lowered
    ):
        return "refusing system path output; stage only to an explicit workspace directory"
    if normalized.endswith("/etc/config/wireless"):
        return "refusing target /etc/config/wireless"
    return None


def _manifest_matches(directory: Path, manifest_raw: bytes) -> bool:
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA_MANIFEST:
        return False
    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != 2:
        return False
    for entry in files:
        if not isinstance(entry, dict):
            return False
        name = entry.get("path")
        if name not in ("wireless.compat.uci", "network-wireless.compat.json"):
            return False
        path = directory / name
        try:
            data = path.read_bytes()
        except OSError:
            return False
        if sha256_bytes(data) != entry.get("sha256") or len(data) != entry.get("size"):
            return False
    return True


def write_artifacts(report: dict[str, Any], output: Path) -> list[str]:
    if not report.get("safe_to_project"):
        raise Refused("evaluation is blocked; no projection artifacts were written")
    reason = _unsafe_output_reason(output)
    if reason:
        raise Refused(reason)
    if output.exists() and not output.is_dir():
        raise Refused("output exists and is not a directory")
    artifacts = build_artifacts(report)
    if output.exists():
        existing = {item.name for item in output.iterdir()}
        unknown = existing - set(ARTIFACT_NAMES)
        if unknown:
            raise Refused(
                "output contains unmanaged entries: " + ", ".join(sorted(unknown))
            )
        target_existing = existing & {
            "wireless.compat.uci",
            "network-wireless.compat.json",
            "manifest.json",
        }
        if target_existing:
            manifest_path = output / "manifest.json"
            if not manifest_path.is_file() or not _manifest_matches(
                output, manifest_path.read_bytes()
            ):
                raise Refused(
                    "output contains unmanaged or modified compatibility artifacts"
                )
    output.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    temp_paths: list[Path] = []
    try:
        for name, data in artifacts.items():
            fd, temp_name = tempfile.mkstemp(
                prefix="." + name + ".", suffix=".tmp", dir=str(output)
            )
            temp_path = Path(temp_name)
            temp_paths.append(temp_path)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_file(temp_path, output / name)
            temp_paths.remove(temp_path)
            written.append(name)
    finally:
        for temp_path in temp_paths:
            try:
                temp_path.unlink()
            except OSError:
                pass
    return written


def check_artifacts(report: dict[str, Any], output: Path) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if not report.get("safe_to_project"):
        return False, ["evaluation is blocked"]
    artifacts = build_artifacts(report)
    for name, expected in artifacts.items():
        path = output / name
        try:
            actual = path.read_bytes()
        except OSError:
            errors.append("missing:" + name)
            continue
        if actual != expected:
            errors.append("mismatch:" + name)
    return not errors, errors


def _load_probe(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    sample = parse_probe(text)
    report = evaluate_sample(sample)
    return sample, report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "evaluate", "check"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--probe", required=True, type=Path)
        if name != "inspect":
            sub.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        _sample, report = _load_probe(args.probe)
    except (OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    if args.command == "inspect":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if not report["safe_to_project"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    if args.command == "evaluate":
        try:
            written = write_artifacts(report, args.output)
        except Refused as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
            return 3
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "output": str(args.output),
                    "written": written,
                },
                ensure_ascii=False,
            )
        )
        return 0
    if args.command == "check":
        ok, errors = check_artifacts(report, args.output)
        print(
            json.dumps(
                {"ok": ok, "errors": errors}, ensure_ascii=False
            )
        )
        return 0 if ok else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
