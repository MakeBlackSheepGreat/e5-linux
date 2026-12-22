#!/usr/bin/env python3
"""Offline tests for the display hard gate inside the NX302J GPU launcher."""

from __future__ import annotations

import io
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
GPU_PATH = HERE / "gpu-lts.py"
BASE_SESSION = TOP / "devices/common/infoscreen/base/session"


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def make_staged_launcher(root: Path) -> dict:
    write_text(root / "etc/e5/device-profile", "nx302j\n")
    upstream = BASE_SESSION.read_bytes().replace(b"\r\n", b"\n")
    session = root / "usr/libexec/e5-infoscreen/session"
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_bytes(upstream)
    session.chmod(0o755)
    module = runpy.run_path(str(GPU_PATH))
    module["stage_gpu"](root)
    return runpy.run_path(str(session))


def make_gate_root(root: Path) -> None:
    write_text(root / "sys/class/net/usb0/carrier", "1\n")
    write_text(root / "sys/class/net/usb0/operstate", "up\n")
    write_text(
        root / "proc/net/tcp",
        "  sl  local_address rem_address   st tx_queue rx_queue\n"
        "   0: 01014DC0:0016 00000000:0000 0A 00000000:00000000\n",
    )
    write_text(root / "proc/uptime", "1000.00 0.00\n")
    write_text(root / "dev/kmsg", "")
    write_text(root / "dev/dri/card0", "fixture\n")
    connector = root / "sys/class/drm/card0-DSI-1"
    write_text(connector / "connector_id", "17\n")
    write_text(connector / "status", "connected\n")
    write_text(connector / "modes", "720x1612\n")
    write_text(connector / "enabled", "enabled\n")
    write_text(connector / "dpms", "On\n")


def make_panfrost_fixture(root: Path):
    dri_file = write_text(root / "panfrost_dri.so", "elf")
    dev_dir = root / "dri"
    sys_dir = root / "drm"
    write_text(dev_dir / "renderD128", "node placeholder\n")
    write_text(sys_dir / "renderD128/device/driver", "panfrost\n")
    write_text(sys_dir / "renderD128/dev", "226:128\n")
    return dev_dir, sys_dir, dri_file


class GpuDisplayGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nx302j-gpu-gate-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.launcher = make_staged_launcher(self.base / "offline-root")
        self.gate_root = self.base / "gate-root"
        make_gate_root(self.gate_root)

    def test_healthy_gate_passes(self):
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertTrue(ok, detail)
        self.assertEqual(detail, "")

    def test_management_and_connector_requirements_fail_closed(self):
        scenarios = (
            ("usb-carrier", "sys/class/net/usb0/carrier", "0\n"),
            ("usb-operstate", "sys/class/net/usb0/operstate", "down\n"),
            (
                "ssh-missing",
                "proc/net/tcp",
                "  sl  local_address rem_address   st\n",
            ),
            (
                "ssh-wrong-port",
                "proc/net/tcp",
                "  sl  local_address rem_address   st\n"
                "   0: 01014DC0:08AE 00000000:0000 0A\n",
            ),
            (
                "ssh-wrong-state",
                "proc/net/tcp",
                "  sl  local_address rem_address   st\n"
                "   0: 01014DC0:0016 00000000:0000 01\n",
            ),
            ("status", "sys/class/drm/card0-DSI-1/status", "disconnected\n"),
            ("mode", "sys/class/drm/card0-DSI-1/modes", "1080x1920\n"),
            ("connector-id", "sys/class/drm/card0-DSI-1/connector_id", "0\n"),
        )
        for name, relative, value in scenarios:
            with self.subTest(name=name):
                root = self.base / ("gate-" + name)
                make_gate_root(root)
                write_text(root / relative, value)
                ok, detail = self.launcher["check_display_gate"](
                    root=root,
                    window=120,
                )
                self.assertFalse(ok)
                self.assertTrue(detail)

    def test_launch_gate_allows_disabled_output_before_compositor(self):
        write_text(
            self.gate_root / "sys/class/drm/card0-DSI-1/enabled",
            "disabled\n",
        )
        write_text(
            self.gate_root / "sys/class/drm/card0-DSI-1/dpms",
            "Off\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertTrue(ok, detail)

        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
            require_active=True,
        )
        self.assertFalse(ok)
        self.assertIn("enabled/dpms On", detail)

    def test_post_start_health_requires_enabled_output(self):
        for name, relative, value in (
            ("enabled", "sys/class/drm/card0-DSI-1/enabled", "disabled\n"),
            ("dpms", "sys/class/drm/card0-DSI-1/dpms", "Off\n"),
        ):
            with self.subTest(name=name):
                root = self.base / ("health-" + name)
                make_gate_root(root)
                write_text(root / relative, value)
                ok, detail = self.launcher["check_display_gate"](
                    root=root,
                    window=120,
                    require_active=True,
                )
                self.assertFalse(ok)
                self.assertIn("enabled/dpms On", detail)

    def test_recent_faults_block_and_stale_faults_age_out(self):
        scenarios = (
            ("irq54", "<4>[  950.000000] Unbalanced enable for IRQ 54\n", "irq54"),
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
        for name, line, category in scenarios:
            with self.subTest(name=name):
                root = self.base / ("log-" + name)
                make_gate_root(root)
                write_text(root / "dev/kmsg", line)
                ok, detail = self.launcher["check_display_gate"](
                    root=root,
                    window=120,
                )
                self.assertFalse(ok)
                self.assertIn(category, detail)

        write_text(
            self.gate_root / "dev/kmsg",
            "<4>[  700.000000] Unbalanced enable for IRQ 54\n"
            "<6>[  990.000000] [drm] dphy driver probe success\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertTrue(ok, detail)

    def test_completed_esd_recovery_clears_only_recovered_display_faults(self):
        write_text(
            self.gate_root / "dev/kmsg",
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
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertTrue(ok, detail)

        write_text(
            self.gate_root / "dev/kmsg",
            "<4>[  950.000000] [drm] Warning: dpu underflow!\n"
            "<6>[  952.000000] [drm] ====== esd recovery end =========\n"
            "<0>[  953.000000] watchdog: CPU5: Watchdog detected "
            "hard LOCKUP on cpu 6\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertFalse(ok)
        self.assertIn("hard_lockup", detail)

        write_text(
            self.gate_root / "dev/kmsg",
            "<4>[  950.000000] [drm] Warning: dpu underflow!\n"
            "<6>[  952.000000] [drm] ====== esd recovery end =========\n"
            "<3>[  953.000000] [drm][dphy_wait_pll_locked] "
            "error: dphy pll can not be locked\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertFalse(ok)
        self.assertIn("dphy", detail)

    def test_raw_kmsg_and_missing_log_are_handled(self):
        write_text(
            self.gate_root / "dev/kmsg",
            "4,1,950000000,-;Unbalanced enable for IRQ 54\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertFalse(ok)
        self.assertIn("irq54", detail)

        (self.gate_root / "dev/kmsg").unlink()
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertFalse(ok)
        self.assertIn("kernel log unavailable", detail)

    def test_kernel_command_line_panic_tokens_do_not_block(self):
        write_text(
            self.gate_root / "dev/kmsg",
            "<6>[  990.000000] Kernel command line: "
            "softlockup_panic=1 hardlockup_panic=1 console=ttyS1\n"
            "<6>[  991.000000] Unknown kernel command line parameters "
            "\"hardlockup_panic=1\", will be passed to user space.\n",
        )
        ok, detail = self.launcher["check_display_gate"](
            root=self.gate_root,
            window=120,
        )
        self.assertTrue(ok, detail)

    def test_guarded_entrypoint_blocks_before_gpu_check_or_exec(self):
        exec_calls = []

        def fail_probe(*args, **kwargs):
            raise AssertionError("GPU probe must not run when display gate fails")

        with mock.patch("sys.stderr", io.StringIO()) as stderr:
            rc = self.launcher["guarded_main"](
                [],
                {"NX_PANFROST_CHECK": "1"},
                display_gate=lambda: (False, "injected display block"),
                run=fail_probe,
                execve=lambda path, argv, env: exec_calls.append((path, argv, env)),
            )
        self.assertEqual(rc, 1)
        self.assertEqual(exec_calls, [])
        self.assertIn("display hard gate blocked", stderr.getvalue())

    def test_guarded_entrypoint_selects_big_cpu_cluster(self):
        with mock.patch.object(
            self.launcher["os"], "sched_setaffinity", create=True
        ) as set_affinity:
            rc = self.launcher["guarded_main"](
                [],
                {},
                display_gate=lambda: (False, "injected display block"),
            )
        self.assertEqual(rc, 1)
        set_affinity.assert_called_once_with(0, self.launcher["FAST_CPU_SET"])

    def test_gpu_check_failure_rechecks_gate_before_upstream_fallback(self):
        dev_dir, sys_dir, dri_file = make_panfrost_fixture(self.gate_root)
        gate_calls = []
        exec_calls = []

        def gate():
            gate_calls.append(True)
            if len(gate_calls) == 1:
                return True, ""
            return False, "fault appeared during GPU probe"

        def failed_probe(*args, **kwargs):
            return SimpleNamespace(returncode=1, stdout="", stderr="gpu failed\n")

        base = {"NX_PANFROST_CHECK": "1"}
        with mock.patch("sys.stderr", io.StringIO()) as stderr:
            rc = self.launcher["guarded_main"](
                [],
                base,
                display_gate=gate,
                dev_dir=dev_dir,
                sys_dir=sys_dir,
                dri_file=dri_file,
                node_number=lambda path: (226, 128),
                readlink=lambda path: "../../../bus/platform/drivers/panfrost",
                command=self.launcher["PANFROST_SMOKE"],
                run=failed_probe,
                execve=lambda path, argv, env: exec_calls.append((path, argv, env)),
            )
        self.assertEqual(rc, 1)
        self.assertEqual(len(gate_calls), 2)
        self.assertEqual(exec_calls, [])
        self.assertIn("GLES check failed", stderr.getvalue())
        self.assertIn("display hard gate blocked", stderr.getvalue())

    def test_guarded_entrypoint_rechecks_gate_before_exec(self):
        gate_calls = []
        exec_calls = []

        def gate():
            gate_calls.append(True)
            return True, ""

        rc = self.launcher["guarded_main"](
            [],
            {},
            display_gate=gate,
            dri_file=self.base / "missing-dri.so",
            execve=lambda path, argv, env: exec_calls.append((path, argv, dict(env))),
        )
        self.assertEqual(rc, 127)
        self.assertEqual(len(gate_calls), 2)
        self.assertEqual(len(exec_calls), 1)
        self.assertEqual(exec_calls[0][0], self.launcher["UPSTREAM"])


if __name__ == "__main__":
    unittest.main()
