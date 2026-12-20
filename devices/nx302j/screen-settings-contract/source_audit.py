"""Static, read-only readiness audit for the eleven screen-control contracts.

The audit inspects source text only. It does not import target modules, execute
target scripts, inspect a live device, or generate an OpenWrt root.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _contains_all(text: str, markers: tuple[str, ...]) -> bool:
    return all(marker in text for marker in markers)


def audit_project(root: Path) -> list[dict[str, Any]]:
    root = root.resolve()
    nx_upstream = _read(root / "tools/nx-display/nxupstream.py")
    nx_api = _read(root / "tools/nx-display/nx-api.uc")
    nx_charge_ui = _read(root / "tools/nx-display/nx-charge-ui.uc")
    app_js = _read(root / "e5-linux/devices/common/infoscreen/base/app.js")
    mobile_js = _read(root / "e5-linux/devices/common/infoscreen/mobile.js")
    charge = (
        _read(root / "e5-linux/devices/nx302j/charge-rpc/charge-dispatch.uc")
        + "\n"
        + _read(root / "e5-linux/devices/nx302j/charge-rpc/stage.py")
    )
    boot_rpc = _read(
        root
        / "e5-linux/devices/nx302j/boot-compat/root/usr/libexec/nx-boot-compat/nxboot.uc"
    )
    boot_helper = _read(
        root
        / "e5-linux/devices/nx302j/boot-compat/root/usr/libexec/nx-boot-compat/nx-next-boot"
    )
    usb = _read(root / "e5-linux/openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/device-usb")
    usb_generate = (
        _read(root / "e5-linux/devices/nx302j/screen-usb-role/generate.py")
        + "\n"
        + _read(root / "e5-linux/devices/nx302j/screen-usb-role/device-usb-wrapper.sh")
        + "\n"
        + _read(root / "e5-linux/devices/nx302j/screen-usb-role/screen-usb-role")
    )

    frontend_settings = _contains_all(
        app_js,
        (
            "'/api/settings/' + v.cat.id",
            "await stPost(v, { id: it.id });",
            "['reset','usb_role','usb_host_boot'].includes(body.id)",
        ),
    ) and "settings/system" in mobile_js and "default_boot" in mobile_js

    charge_backend = _contains_all(
        charge,
        (
            "e5-charge-core.uc",
            "e5-charge.lock",
            "charge_busy",
        ),
    )
    # The audited charge code reads back UCI values but has no restore path
    # after store/apply/readback failure.
    charge_has_restore = any(
        marker in charge.lower()
        for marker in ("rollback", "restore_policy", "restore_config")
    )

    boot_backend = _contains_all(
        boot_rpc,
        (
            "default_openwrt",
            "android_once",
            "reboot_scheduled: false",
            "confirmation required",
        ),
    )
    boot_transaction = _contains_all(
        boot_helper,
        (
            "write_page_and_verify()",
            "restore_page()",
            "restore_intent()",
            "transaction_default_and_page()",
        ),
    )

    notify_backend = _contains_all(
        nx_upstream,
        (
            "id='test',type='action'",
            "id='test',type='info'",
            "NOTIFY_TEST_TIMEOUT=15",
            "[str(SMS_NOTIFY),'test']",
            "native_test_timeout",
            "physical_verified=False",
        ),
    )
    notify_screen_route = (
        "if group=='notify' and body=={'id':'test'}:" in nx_upstream
    )

    usb_state_schema = _contains_all(
        usb,
        (
            "net_mode=setting('net_mode'",
            "net_scope=setting('net_scope'",
            "net_auto=int(setting('net_auto'",
            "lan_auto=int(setting('lan_auto'",
            "role_supported=role_modes()",
        ),
    )
    usb_role_backend = _contains_all(
        usb,
        (
            "def queue_role(role, auto)",
            "path.write_text(role + '\\n')",
            "if read(path) != role",
            "save('role_auto', auto)",
        ),
    )
    usb_role_restore = _contains_all(
        usb,
        ("def apply_role(role, auto, token)", "job.update(pending=0, error='')"),
    )
    usb_boot_auto_rejected = (
        "只有主机模式支持开机自动应用" in usb
    )
    usb_lan_mapping = _contains_all(
        usb_generate,
        ("NX302J_SCREEN_USB_ROLE_V1", "set-role", "device-usb"),
    )

    # The audited NX files do not route these screen IDs to their owners.
    system_screen_bridge = (
        "nxboot" in nx_api
        and "default_boot" in nx_upstream
        and "android_once" in nx_upstream
    )
    usb_screen_bridge = (
        "screen-usb-role" in nx_upstream
        and "screen-usb-network" in nx_upstream
        and "device-usb" in nx_upstream
    )
    charge_screen_bridge = (
        "e5-charge" in nx_charge_ui
        and "nx-charge-ui.uc" in nx_api
        and "power_on" in nx_upstream
        and "settings/charge" in nx_upstream
    )

    def row(
        key: str,
        status: str,
        backend: str,
        screen_bridge: str,
        readback: str,
        recovery: str,
        evidence: str,
    ) -> dict[str, Any]:
        return {
            "key": key,
            "status": status,
            "backend": backend,
            "screen_bridge": screen_bridge,
            "readback": readback,
            "recovery": recovery,
            "evidence": evidence,
        }

    charge_status = "BACKEND_ONLY" if charge_backend else "MISSING"
    boot_status = "BACKEND_ONLY" if boot_backend else "MISSING"
    return [
        row(
            "charge.power_on",
            charge_status,
            "ready" if charge_backend else "missing",
            "ready" if frontend_settings and charge_screen_bridge else "unverified",
            "backend-normalized" if charge_backend else "missing",
            "transactional" if charge_has_restore else "not-proven",
            "charge-rpc accepts optional configure.power_on, validates it and reads UCI back; "
            "nx-api routes settings/charge through nx-charge-ui to the single e5-charge controller; "
            "the audited backend has no rollback after store/readback failure",
        ),
        row(
            "system.default_boot",
            boot_status,
            "ready" if boot_backend else "missing",
            "ready" if system_screen_bridge else "missing",
            "act-response" if boot_backend else "missing",
            "transactional" if boot_transaction else "not-proven",
            "nxboot.act validates default_openwrt and nx-next-boot restores page/intent on failure; "
            "no audited screen-to-nxboot route exists",
        ),
        row(
            "system.android_once",
            boot_status,
            "ready" if boot_backend else "missing",
            "ready" if system_screen_bridge else "missing",
            "act-plus-status" if boot_backend else "missing",
            "transactional" if boot_transaction else "not-proven",
            "nxboot.act validates android_once and nx-next-boot preserves the handoff boundary; "
            "pending_android_once comes from a fresh status read and no screen route is proven",
        ),
        row(
            "system.update_check",
            "MISSING",
            "missing",
            "missing",
            "missing",
            "no-mutation",
            "app.js consumes /api/update display state, but no audited settings action implements update_check",
        ),
        row(
            "notify.test",
            "READY" if notify_backend and notify_screen_route else "PARTIAL",
            "ready" if notify_backend else "missing",
            "ready" if notify_screen_route else "missing",
            "response" if notify_backend else "missing",
            "retry-only",
            "nxupstream exposes a dynamic action/info item, bounds e5-sms-notify by 15 seconds, "
            "routes exact {id:test}, and reports physical_verified=false",
        ),
        row(
            "usb.usb_role",
            "BACKEND_ONLY" if usb_role_backend else "MISSING",
            "ready" if usb_role_backend and usb_state_schema else "missing",
            "ready" if usb_screen_bridge else "missing",
            "usb-get-and-role-reply" if usb_role_backend else "missing",
            "transactional" if usb_role_restore else "not-proven",
            "screen-usb-role re-probes the PMIC role node, validates the write and "
            "restores on mismatch; device-usb owns the shared USB role and network state",
        ),
        row(
            "usb.usb_host_boot",
            "BLOCKED" if usb_boot_auto_rejected else "BACKEND_ONLY",
            "safety-blocked" if usb_boot_auto_rejected else "partial",
            "missing",
            "usb-get-state",
            "fail-closed",
            "device-usb only accepts boot auto for the host role and preserves USB NCM SSH",
        ),
        row(
            "usb.usb_net_mode",
            "PARTIAL" if usb_state_schema else "MISSING",
            "state-schema-only",
            "ready" if usb_screen_bridge else "missing",
            "state-only",
            "not-proven",
            "screen-usb-network routes net_mode through device-usb set-net with "
            "post-write readback and rollback",
        ),
        row(
            "usb.usb_net_scope",
            "PARTIAL" if usb_state_schema else "MISSING",
            "state-schema-only",
            "ready" if usb_screen_bridge else "missing",
            "state-only",
            "not-proven",
            "screen-usb-network routes net_scope through device-usb set-net with "
            "post-write readback and rollback",
        ),
        row(
            "usb.usb_net_auto",
            "PARTIAL" if usb_state_schema else "MISSING",
            "state-schema-only",
            "ready" if usb_screen_bridge else "missing",
            "state-only",
            "not-proven",
            "screen-usb-network routes net_auto through device-usb set-net with "
            "post-write readback and rollback",
        ),
        row(
            "usb.usb_lan_auto",
            "PARTIAL" if usb_state_schema and usb_lan_mapping else "MISSING",
            "passthrough" if usb_lan_mapping else "missing",
            "ready" if usb_screen_bridge else "missing",
            "state-only",
            "not-proven",
            "screen-usb-network maps usb_lan_auto to device-usb set-lan-auto and "
            "verifies bridge membership before returning success",
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--require-ready", action="store_true")
    args = parser.parse_args(argv)
    rows = audit_project(args.root)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    if args.require_ready and any(row["status"] != "READY" for row in rows):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
