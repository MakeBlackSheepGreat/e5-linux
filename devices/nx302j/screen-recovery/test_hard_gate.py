#!/usr/bin/env python3
"""Offline tests for the NX302J display recovery hard gate."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
RUNTIME_PATH = HERE / "screen_recovery.py"
SPEC = importlib.util.spec_from_file_location(
    "nx302j_screen_recovery_hard_gate",
    RUNTIME_PATH,
)
runtime = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = runtime
SPEC.loader.exec_module(runtime)

BOOT_ID = "11111111-2222-3333-4444-555555555555"


def write_text(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def set_management(
    root: Path,
    *,
    usb: bool = True,
    ssh: bool = True,
) -> None:
    write_text(root, "sys/class/net/usb0/carrier", "1\n" if usb else "0\n")
    write_text(root, "sys/class/net/usb0/operstate", "up\n" if usb else "down\n")
    write_text(root, "proc/sys/kernel/random/boot_id", BOOT_ID + "\n")
    if ssh:
        write_text(
            root,
            "proc/net/tcp",
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 01014DC0:0016 00000000:0000 0A 00000000:00000000\n",
        )
    else:
        write_text(
            root,
            "proc/net/tcp",
            "  sl  local_address rem_address   st tx_queue rx_queue\n",
        )


def set_connector(
    root: Path,
    *,
    status: str = "connected",
    modes: str = "720x1612\n",
    enabled: str = "enabled",
    dpms: str = "On",
) -> None:
    write_text(root, "sys/class/drm/card0-DSI-1/connector_id", "17\n")
    write_text(root, "sys/class/drm/card0-DSI-1/status", status + "\n")
    write_text(root, "sys/class/drm/card0-DSI-1/modes", modes)
    write_text(root, "sys/class/drm/card0-DSI-1/enabled", enabled + "\n")
    write_text(root, "sys/class/drm/card0-DSI-1/dpms", dpms + "\n")
    write_text(root, "dev/dri/card0", "fixture\n")


def set_log(root: Path, text: str, uptime: str = "1000.00 0.00\n") -> None:
    write_text(root, "dev/kmsg", text)
    write_text(root, "proc/uptime", uptime)


def add_process(root: Path, pid: int, name: str) -> None:
    write_text(root, f"proc/{pid}/comm", name + "\n")
    (root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)


def add_touch(root: Path) -> None:
    write_text(
        root,
        "sys/class/input/event2/device/name",
        runtime.TOUCH_NAME + "\n",
    )
    write_text(root, "proc/201/fd/3", "/dev/input/event2\n")


def mark_modules_loaded(root: Path) -> None:
    write_text(
        root,
        "proc/modules",
        "sprd_vpu_pw_domain 16384 0 - Live 0x0\n"
        "sprd_drm 733184 0 - Live 0x0\n",
    )


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> float:
        return 1760000000.0 + self.now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.now += seconds


class FakeRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def run(self, argv, timeout, env=None):
        call = {
            "argv": [str(part) for part in argv],
            "timeout": timeout,
            "env": None if env is None else dict(env),
        }
        self.calls.append(call)
        if self.handler is not None:
            result = self.handler(call)
            if result is not None:
                return result
        return runtime.CommandResult(0)


def command_equals(call, executable: str, argument: str) -> bool:
    return (
        len(call["argv"]) == 2
        and call["argv"][1] == argument
        and call["argv"][0].endswith(executable)
    )


class HardGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nx302j-hard-gate-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "root"
        self.state = self.base / "state"
        self.reset()

    def reset(self):
        if self.root.exists():
            shutil.rmtree(self.root)
        if self.state.exists():
            shutil.rmtree(self.state)
        self.root.mkdir(parents=True)
        self.config = runtime.RecoveryConfig(
            sysroot=self.root,
            state_dir=self.state,
            management_timeout=1.0,
            module_timeout=1.0,
            display_timeout=1.0,
            service_timeout=1.0,
            touch_timeout=2.0,
            total_timeout=20.0,
            poll_interval=0.25,
            query_timeout=1.0,
            query_retry=0.5,
            log_window_seconds=120.0,
            health_confirmations=2,
        )

    def prepare_healthy(self):
        set_management(self.root)
        set_connector(self.root)
        set_log(self.root, "")
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

    def healthy_handler(self, call):
        if command_equals(call, "nx-e5", "start"):
            add_process(self.root, 201, "cage")
            add_process(self.root, 202, "cog")
            add_touch(self.root)
        elif call["argv"][-1] == "stop":
            for pid in (201, 202):
                shutil.rmtree(self.root / f"proc/{pid}", ignore_errors=True)
        return None

    def run_with_handler(self, handler=None, query=None):
        return runtime.run_recovery(
            self.config,
            runner=FakeRunner(handler or self.healthy_handler),
            clock=FakeClock(),
            query=query or (lambda *args: (True, "ok")),
            signal_process=lambda pid, sig: None,
        )

    def test_management_gate_precedes_modules_and_display(self):
        set_management(self.root, usb=False, ssh=True)
        set_connector(self.root)
        set_log(self.root, "")
        queries = []
        runner = FakeRunner()
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: queries.append(args) or (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "management_unavailable")
        self.assertEqual(runner.calls, [])
        self.assertEqual(queries, [])

    def test_connector_must_be_connected_with_expected_mode(self):
        scenarios = (
            ("disconnected", dict(status="disconnected")),
            ("wrong-mode", dict(modes="1080x1920\n")),
        )
        for name, changes in scenarios:
            with self.subTest(name=name):
                self.reset()
                self.prepare_healthy()
                set_connector(self.root, **changes)
                result = self.run_with_handler()
                self.assertEqual(result["outcome"], "failed")
                self.assertEqual(result["reason"], "display_unavailable")
                self.assertNotIn(
                    '"event": "graphics_start"',
                    (self.state / "run.log").read_text(encoding="utf-8"),
                )

    def test_disabled_connector_is_left_for_post_start_health(self):
        for name, changes in (
            ("disabled", dict(enabled="disabled")),
            ("dpms-off", dict(dpms="Off")),
        ):
            with self.subTest(name=name):
                self.reset()
                self.prepare_healthy()
                set_connector(self.root, **changes)
                result = self.run_with_handler()
                self.assertEqual(result["outcome"], "failed")
                self.assertEqual(result["reason"], "health_timeout")
                self.assertIn("display", result["detail"])
                self.assertIn(
                    '"event": "graphics_start"',
                    (self.state / "run.log").read_text(encoding="utf-8"),
                )

    def test_recent_display_faults_block_before_graphics_start(self):
        scenarios = (
            (
                "irq54",
                "<4>[  950.000000] Unbalanced enable for IRQ 54\n",
                "irq54",
            ),
            (
                "dphy",
                "<3>[  951.000000] [drm][dphy_wait_pll_locked] "
                "error: dphy pll can not be locked\n",
                "dphy",
            ),
            (
                "te",
                "<3>[  952.000000] [drm:sprd_panel_te_check] "
                "*ERROR* TE esd timeout.\n",
                "te",
            ),
            (
                "esd",
                "<6>[  953.000000] [drm] ====== esd recovery start ========\n",
                "esd",
            ),
            (
                "underflow",
                "<4>[  954.000000] [drm] Warning: dpu underflow!\n",
                "underflow",
            ),
            (
                "hard-lockup",
                "<0>[  955.000000] watchdog: CPU5: Watchdog detected "
                "hard LOCKUP on cpu 6\n",
                "hard_lockup",
            ),
            (
                "dsi-fifo",
                "<3>[  956.000000] [drm][dsi_wait_tx_payload_fifo_empty] "
                "tx payload fifo is not empty\n",
                "dsi_fifo",
            ),
        )
        for name, log_line, category in scenarios:
            with self.subTest(name=name):
                self.reset()
                self.prepare_healthy()
                set_log(self.root, log_line)
                result = self.run_with_handler()
                self.assertEqual(result["outcome"], "failed")
                self.assertEqual(result["reason"], "display_unavailable")
                self.assertIn(category, result["detail"])
                gate = json.loads(
                    (self.state / "status.json").read_text(encoding="utf-8")
                )["display_gate"]
                categories = {
                    item
                    for entry in gate["kernel_log"]["recent"]
                    for item in entry["categories"]
                }
                self.assertIn(category, categories)
                self.assertNotIn(
                    '"event": "graphics_start"',
                    (self.state / "run.log").read_text(encoding="utf-8"),
                )

    def test_stale_faults_and_benign_dphy_lines_are_allowed(self):
        self.prepare_healthy()
        set_log(
            self.root,
            "<4>[  700.000000] Unbalanced enable for IRQ 54\n"
            "<3>[  710.000000] [drm][dphy_wait_pll_locked] "
            "error: dphy pll can not be locked\n"
            "<6>[  990.000000] [drm] dphy driver probe success\n"
            "<6>[  991.000000] [drm] esd check ok\n",
        )
        result = self.run_with_handler()
        self.assertEqual(result["outcome"], "success")
        self.assertTrue(result["health"]["log_ok"])

    def test_completed_esd_recovery_clears_recovered_display_faults(self):
        self.prepare_healthy()
        set_log(
            self.root,
            "<4>[  950.000000] [drm] Warning: dpu underflow!\n"
            "<3>[  951.000000] [drm:sprd_panel_te_check] "
            "*ERROR* TE esd timeout.\n"
            "<6>[  952.000000] [drm] ====== esd recovery start ========\n"
            "<3>[  953.000000] [drm][dphy_wait_pll_locked] "
            "error: dphy pll can not be locked\n"
            "<3>[  954.000000] [drm:sprd_dphy_enable [sprd_drm]] "
            "*ERROR* sprd dphy init failed, power-cycle retry 1\n"
            "<6>[  955.000000] [drm] ====== esd recovery end =========\n",
        )
        recent = runtime.inspect_kernel_log(self.config)
        self.assertTrue(recent["ok"], recent)
        self.assertEqual(recent["recent_count"], 0)
        result = self.run_with_handler()
        self.assertEqual(result["outcome"], "success")
        self.assertTrue(result["health"]["log_ok"])

        set_log(
            self.root,
            "<4>[  950.000000] [drm] Warning: dpu underflow!\n"
            "<6>[  952.000000] [drm] ====== esd recovery end =========\n"
            "<3>[  953.000000] [drm][dphy_wait_pll_locked] "
            "error: dphy pll can not be locked\n",
        )
        after = runtime.inspect_kernel_log(self.config)
        self.assertFalse(after["ok"])
        self.assertEqual(after["recent_count"], 1)
        self.assertIn("dphy", after["recent"][0]["categories"])

        set_log(
            self.root,
            "<4>[  950.000000] [drm] Warning: dpu underflow!\n"
            "<6>[  952.000000] [drm] ====== esd recovery end =========\n"
            "<0>[  953.000000] watchdog: CPU5: Watchdog detected "
            "hard LOCKUP on cpu 6\n",
        )
        lockup = runtime.inspect_kernel_log(self.config)
        self.assertFalse(lockup["ok"])
        self.assertEqual(lockup["recent_count"], 1)
        self.assertIn("hard_lockup", lockup["recent"][0]["categories"])

    def test_missing_kernel_log_fails_closed(self):
        self.prepare_healthy()
        (self.root / "dev/kmsg").unlink()
        result = self.run_with_handler()
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "display_unavailable")
        self.assertIn("kernel log is unavailable", result["detail"])
        self.assertNotIn(
            '"event": "graphics_start"',
            (self.state / "run.log").read_text(encoding="utf-8"),
        )

    def test_raw_kmsg_timestamp_uses_recent_window(self):
        self.prepare_healthy()
        set_log(
            self.root,
            "4,1,950000000,-;Unbalanced enable for IRQ 54\n",
            uptime="1000.00 0.00\n",
        )
        recent = runtime.inspect_kernel_log(self.config)
        self.assertFalse(recent["ok"])
        self.assertEqual(recent["recent"][0]["categories"], ["irq54"])
        self.assertAlmostEqual(recent["recent"][0]["timestamp"], 950.0)

        set_log(
            self.root,
            "4,1,950000000,-;Unbalanced enable for IRQ 54\n",
            uptime="1200.00 0.00\n",
        )
        stale = runtime.inspect_kernel_log(self.config)
        self.assertTrue(stale["ok"])
        self.assertEqual(stale["recent_count"], 0)

    def test_health_recheck_stops_graphics_when_fault_appears(self):
        self.prepare_healthy()

        def handler(call):
            result = self.healthy_handler(call)
            if command_equals(call, "nx-e5", "start"):
                set_log(
                    self.root,
                    "<4>[  999.000000] [drm] Warning: dpu underflow!\n",
                )
            return result

        result = self.run_with_handler(handler)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_timeout")
        self.assertIn("kernel_log", result["detail"])
        self.assertTrue(result["ssh_retained"])
        self.assertFalse(result["health"]["log_ok"])
        log = (self.state / "run.log").read_text(encoding="utf-8")
        self.assertIn('"event": "graphics_stopped"', log)

    def test_gate_is_rechecked_after_legacy_stop_before_graphics_start(self):
        self.prepare_healthy()
        write_text(self.root, "etc/init.d/nx-display", "#!/bin/sh\n")

        def handler(call):
            if command_equals(call, "nx-display", "stop"):
                set_connector(self.root, status="disconnected")
            return self.healthy_handler(call)

        result = self.run_with_handler(handler)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "display_unavailable")
        log = (self.state / "run.log").read_text(encoding="utf-8")
        self.assertIn('"event": "display_gate_blocked_before_start"', log)
        self.assertNotIn('"event": "graphics_start"', log)

    def test_log_window_configuration_is_bounded(self):
        config = runtime.RecoveryConfig.from_environment(
            {"NX_SCREEN_RECOVERY_LOG_WINDOW": "30"},
            sysroot=self.root,
            state_dir=self.state,
        )
        self.assertEqual(config.log_window_seconds, 30.0)
        for value in ("0", "3601", "nan", "bad"):
            with self.subTest(value=value), self.assertRaises(runtime.RecoveryError):
                runtime.RecoveryConfig.from_environment(
                    {"NX_SCREEN_RECOVERY_LOG_WINDOW": value},
                    sysroot=self.root,
                    state_dir=self.state,
                )


if __name__ == "__main__":
    unittest.main()
