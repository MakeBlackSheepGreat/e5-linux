#!/usr/bin/env python3
"""Complete offline policy tests for the NX302J screen recovery runtime."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import ctypes
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
RUNTIME_PATH = HERE / "screen_recovery.py"
SPEC = importlib.util.spec_from_file_location("nx302j_screen_recovery", RUNTIME_PATH)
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


def remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def set_management(root: Path, *, usb: bool = True, ssh: bool = True) -> None:
    write_text(root, "sys/class/net/usb0/carrier", "1\n" if usb else "0\n")
    write_text(root, "sys/class/net/usb0/operstate", "up\n" if usb else "down\n")
    write_text(root, "dev/kmsg", "")
    write_text(root, "proc/uptime", "1000.00 0.00\n")
    write_text(root, "proc/sys/kernel/random/boot_id", BOOT_ID + "\n")
    if ssh:
        write_text(
            root,
            "proc/net/tcp",
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 01014DC0:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 1 1 0 0\n",
        )
    else:
        write_text(
            root,
            "proc/net/tcp",
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n",
        )


def set_connector(
    root: Path,
    *,
    status: str = "connected",
    modes: str = "720x1612\n",
    enabled: str = "enabled",
    dpms: str = "On",
) -> Path:
    connector = root / "sys/class/drm/card0-DSI-1"
    write_text(root, "sys/class/drm/card0-DSI-1/connector_id", "17\n")
    write_text(root, "sys/class/drm/card0-DSI-1/status", status + "\n")
    write_text(root, "sys/class/drm/card0-DSI-1/modes", modes)
    write_text(root, "sys/class/drm/card0-DSI-1/enabled", enabled + "\n")
    write_text(root, "sys/class/drm/card0-DSI-1/dpms", dpms + "\n")
    write_text(root, "dev/dri/card0", "fixture\n")
    return connector


def add_touch(root: Path, *, event: str = "event2", cage_fd: bool = True) -> None:
    write_text(
        root,
        f"sys/class/input/{event}/device/name",
        runtime.TOUCH_NAME + "\n",
    )
    if cage_fd:
        write_text(root, "proc/201/fd/3", f"/dev/input/{event}\n")


def add_process(root: Path, pid: int, name: str) -> None:
    write_text(root, f"proc/{pid}/comm", name + "\n")
    (root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)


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
        self.on_sleep = None

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> float:
        return 1760000000.0 + self.now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.now += seconds
            if self.on_sleep is not None:
                self.on_sleep(self.now)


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
    return len(call["argv"]) == 2 and call["argv"][1] == argument and call["argv"][0].endswith(executable)


class ScreenRecoveryFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nx302j-screen-recovery-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        self.state = Path(self.temp.name) / "state"
        self.config = runtime.RecoveryConfig(
            sysroot=self.root,
            state_dir=self.state,
            management_timeout=2.0,
            module_timeout=1.0,
            display_timeout=2.0,
            service_timeout=1.0,
            touch_timeout=3.0,
            total_timeout=20.0,
            poll_interval=0.25,
            query_timeout=1.0,
            query_retry=0.75,
            health_confirmations=2,
        )

    def prepare_display(self):
        set_management(self.root)
        set_connector(self.root)

    def test_happy_path_waits_for_ssh_then_modules_then_touch_and_reads_back(self):
        set_management(self.root)
        connector = set_connector(
            self.root,
            status="unknown",
            modes="",
            enabled="disabled",
            dpms="Off",
        )
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        query_calls = []
        runner = None

        def query(card_node, connector_id):
            query_calls.append((str(card_node), connector_id))
            write_text(
                self.root,
                "sys/class/drm/card0-DSI-1/status",
                "connected\n",
            )
            write_text(
                self.root,
                "sys/class/drm/card0-DSI-1/modes",
                "720x1612\n",
            )
            write_text(
                self.root,
                "sys/class/drm/card0-DSI-1/enabled",
                "enabled\n",
            )
            write_text(
                self.root,
                "sys/class/drm/card0-DSI-1/dpms",
                "On\n",
            )
            return True, "GETCONNECTOR completed"

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                write_text(self.root, "sys/class/drm/card0-DSI-1/enabled", "enabled\n")
                write_text(self.root, "sys/class/drm/card0-DSI-1/dpms", "On\n")
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
            return None

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=query,
        )

        self.assertEqual(result["outcome"], "success")
        self.assertEqual(query_calls, [(str(self.root / "dev/dri/card0"), 17)])
        commands = [call["argv"] for call in runner.calls]
        self.assertEqual(
            commands,
            [
                ["modprobe", "sprd_vpu_pw_domain"],
                ["modprobe", "sprd_drm"],
                [str(self.root / "etc/init.d/nx-e5"), "start"],
            ],
        )
        start = runner.calls[-1]
        self.assertEqual(start["env"]["WLR_LIBINPUT_NO_DEVICES"], "1")
        self.assertEqual(
            (connector / "status").read_text(encoding="utf-8").strip(),
            "connected",
        )
        self.assertFalse(result["reboot_requested"])
        self.assertTrue(result["ssh_retained"])
        self.assertTrue(result["health"]["healthy"])
        self.assertTrue(result["health"]["touch"]["cage_owns_fd"])
        self.assertTrue(result["health"]["display"]["healthy"])
        self.assertEqual(result["health"]["confirmations"], 2)
        persisted = json.loads((self.state / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["outcome"], "success")
        self.assertEqual(persisted["health"]["graphics"]["service"], "nx-e5")
        self.assertIn('"event": "health_ready"', (self.state / "run.log").read_text(encoding="utf-8"))
        marker = self.root / "run/.trial-guard/health-ok"
        self.assertTrue(marker.is_file())
        self.assertEqual(
            marker.read_text(encoding="ascii"),
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )
        self.assertTrue(persisted["health_marker"]["published"])

    def test_repeated_healthy_run_short_circuits_without_restarting_graphics(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
            return None

        first_runner = FakeRunner(handle)
        first = runtime.run_recovery(
            self.config,
            runner=first_runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(first["outcome"], "success")
        self.assertEqual(
            [call["argv"][-1] for call in first_runner.calls],
            ["start"],
        )

        second_runner = FakeRunner()
        second = runtime.run_recovery(
            self.config,
            runner=second_runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(second["outcome"], "success")
        self.assertEqual(second_runner.calls, [])
        self.assertEqual(second["health_marker"]["boot_id"], BOOT_ID)
        self.assertIn(
            '"event": "already_healthy"',
            (self.state / "run.log").read_text(encoding="utf-8"),
        )
        marker = self.root / "run/.trial-guard/health-ok"
        self.assertEqual(
            marker.read_text(encoding="ascii"),
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )

    def test_failed_recovery_clears_marker_even_with_early_run_stay(self):
        set_management(self.root, ssh=False)
        set_connector(self.root)
        write_text(self.root, "run/stay", "")
        marker = self.root / "run/.trial-guard/health-ok"
        write_text(
            self.root,
            "run/.trial-guard/health-ok",
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )
        runner = FakeRunner()
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "management_unavailable")
        self.assertFalse(marker.exists())
        self.assertTrue((self.root / "run/stay").exists())
        self.assertEqual(runner.calls, [])

    def test_missing_boot_id_fails_closed_without_marker_or_commands(self):
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        (self.root / "proc/sys/kernel/random/boot_id").unlink()
        write_text(
            self.root,
            "run/.trial-guard/health-ok",
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )
        runner = FakeRunner()
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "boot_id_unavailable")
        self.assertEqual(runner.calls, [])
        self.assertFalse((self.root / "run/.trial-guard/health-ok").exists())

    def test_health_marker_write_failure_stops_graphics_and_fails(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
            elif call["argv"][-1] == "stop":
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
            return None

        runner = FakeRunner(handle)
        with mock.patch.object(
            runtime,
            "_publish_health_marker",
            side_effect=runtime.HealthMarkerError("simulated write failure"),
        ):
            result = runtime.run_recovery(
                self.config,
                runner=runner,
                clock=FakeClock(),
                query=lambda *args: (True, "ok"),
                signal_process=lambda pid, sig: None,
            )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_marker_failed")
        self.assertFalse((self.root / "run/.trial-guard/health-ok").exists())
        self.assertTrue(any(call["argv"][-1] == "stop" for call in runner.calls))
        self.assertTrue(result["ssh_retained"])

    def test_symlink_health_marker_is_unlinked_not_followed(self):
        set_management(self.root, ssh=False)
        set_connector(self.root)
        marker_dir = self.root / "run/.trial-guard"
        marker_dir.mkdir(parents=True)
        target = self.root / "outside-marker-target"
        target.write_text(
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
            encoding="ascii",
        )
        try:
            (marker_dir / "health-ok").symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable in this test environment")
        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(),
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse((marker_dir / "health-ok").exists())
        self.assertTrue(target.is_file())
        self.assertIn(
            runtime.HEALTH_MARKER_MAGIC,
            target.read_text(encoding="ascii"),
        )

    def test_state_recorder_failure_still_clears_old_marker_and_releases_lock(self):
        self.state.mkdir(parents=True, exist_ok=True)
        marker = self.root / "run/.trial-guard/health-ok"
        write_text(
            self.root,
            "run/.trial-guard/health-ok",
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )
        with mock.patch.object(
            runtime,
            "StateRecorder",
            side_effect=OSError("simulated state initialization failure"),
        ):
            with self.assertRaisesRegex(
                OSError, "simulated state initialization failure"
            ):
                runtime.run_recovery(
                    self.config,
                    runner=FakeRunner(),
                    clock=FakeClock(),
                    query=lambda *args: (True, "ok"),
                )
        self.assertFalse(marker.exists())
        lock = runtime._acquire_lock(self.state)
        runtime._release_lock(self.state, lock)

    def test_unsafe_marker_directory_fails_closed_without_commands(self):
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        write_text(self.root, "run/.trial-guard", "regular file\n")
        runner = FakeRunner()
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_marker_failed")
        self.assertEqual(runner.calls, [])

    def test_busy_peer_does_not_clear_its_health_marker(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "run.lock").mkdir()
        marker = self.root / "run/.trial-guard/health-ok"
        write_text(
            self.root,
            "run/.trial-guard/health-ok",
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )
        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(),
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "busy")
        self.assertTrue(marker.is_file())
        self.assertEqual(
            marker.read_text(encoding="ascii"),
            f"{runtime.HEALTH_MARKER_MAGIC} boot={BOOT_ID}\n",
        )

    def test_stop_graphics_commands_share_one_bounded_service_budget(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        for service in (
            "nx-e5",
            "nx-display",
            "e5-infoscreen",
            "nx-session",
        ):
            write_text(self.root, f"etc/init.d/{service}", "#!/bin/sh\n")
        clock = FakeClock()

        def handle(call):
            if call["argv"][-1] == "start":
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
            elif call["argv"][-1] == "stop":
                clock.now += call["timeout"]
                return runtime.CommandResult(124, stderr="hang", timed_out=True)
            return None

        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(handle),
            clock=clock,
            query=lambda *args: (True, "ok"),
            signal_process=lambda pid, sig: None,
        )
        self.assertEqual(result["outcome"], "failed")
        stop = result["stop"]
        self.assertEqual(len(stop["commands"]), 4)
        self.assertAlmostEqual(
            sum(item["timeout"] for item in stop["commands"]),
            self.config.service_timeout,
            places=6,
        )
        self.assertEqual(
            stop["service_timeout_budget"],
            self.config.service_timeout,
        )
        self.assertLessEqual(
            stop["process_fallback_budget"],
            runtime.MAX_PROCESS_FALLBACK_SECONDS,
        )

    def test_no_ssh_blocks_modules_and_graphics(self):
        set_management(self.root, ssh=False)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        clock = FakeClock()
        runner = FakeRunner()
        queries = []

        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=clock,
            query=lambda *args: queries.append(args) or (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "management_unavailable")
        self.assertEqual(runner.calls, [])
        self.assertEqual(queries, [])
        self.assertAlmostEqual(clock.now - 100.0, 2.0, places=6)
        self.assertFalse(result["ssh_retained"])

    def test_module_failure_never_starts_graphics(self):
        self.prepare_display()
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if call["argv"] == ["modprobe", "sprd_vpu_pw_domain"]:
                return runtime.CommandResult(1, stderr="module missing")
            return None

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "display_module_failure")
        self.assertEqual([call["argv"] for call in runner.calls], [["modprobe", "sprd_vpu_pw_domain"]])
        self.assertTrue(result["ssh_retained"])

    def test_unknown_and_empty_modes_deadlock_is_queried_and_bounded(self):
        set_management(self.root)
        set_connector(
            self.root,
            status="unknown",
            modes="",
            enabled="disabled",
            dpms="Off",
        )
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        clock = FakeClock()
        runner = FakeRunner()
        queries = []

        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=clock,
            query=lambda *args: queries.append(args) or (True, "still unknown"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "display_unavailable")
        self.assertGreaterEqual(len(queries), 3)
        self.assertLessEqual(clock.now - 100.0, 2.0 + 0.25)
        self.assertEqual(
            [call["argv"] for call in runner.calls],
            [
                ["modprobe", "sprd_vpu_pw_domain"],
                ["modprobe", "sprd_drm"],
            ],
        )
        self.assertFalse(
            any(
                command_equals(call, "nx-e5", "start")
                for call in runner.calls
            )
        )
        self.assertEqual(result["query"]["count"], len(queries))

    def test_late_touch_restarts_graphics_once_after_device_appears(self):
        self.config = runtime.RecoveryConfig(
            **{
                **self.config.__dict__,
                "touch_timeout": 12.0,
            }
        )
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        clock = FakeClock()
        touch_start = {}
        starts = {"count": 0}

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                starts["count"] += 1
                write_text(self.root, "sys/class/drm/card0-DSI-1/enabled", "enabled\n")
                write_text(self.root, "sys/class/drm/card0-DSI-1/dpms", "On\n")
                if starts["count"] == 1:
                    add_process(self.root, 201, "cage")
                    add_process(self.root, 202, "cog")
                    touch_start["at"] = clock.now + 10.0
                else:
                    add_process(self.root, 203, "cage")
                    add_process(self.root, 204, "cog")
                    add_touch(self.root, cage_fd=False)
                    write_text(
                        self.root,
                        "proc/203/fd/3",
                        "/dev/input/event2\n",
                    )
            elif command_equals(call, "nx-e5", "stop"):
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
                remove_tree(self.root / "proc/203")
                remove_tree(self.root / "proc/204")
            return None

        def on_sleep(now):
            if "at" in touch_start and now >= touch_start["at"] and not (
                self.root / "sys/class/input/event2/device/name"
            ).exists():
                add_touch(self.root, cage_fd=False)

        clock.on_sleep = on_sleep
        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=clock,
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "success")
        starts = [call for call in runner.calls if command_equals(call, "nx-e5", "start")]
        stops = [call for call in runner.calls if command_equals(call, "nx-e5", "stop")]
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(stops), 1)
        self.assertGreaterEqual(clock.now - touch_start["at"], 0.0)
        self.assertLess(clock.now - touch_start["at"], 3.0)
        log = (self.state / "run.log").read_text(encoding="utf-8")
        self.assertIn('"event": "late_touch_rejoin"', log)

    def test_health_failure_stops_all_graphics_but_keeps_ssh(self):
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")
        write_text(self.root, "etc/init.d/nx-display", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                write_text(self.root, "sys/class/drm/card0-DSI-1/enabled", "enabled\n")
                write_text(self.root, "sys/class/drm/card0-DSI-1/dpms", "On\n")
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
            elif call["argv"][-1] == "stop":
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
            return None

        runner = FakeRunner(handle)
        clock = FakeClock()
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=clock,
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_timeout")
        self.assertIn("touch", result["detail"])
        self.assertTrue(result["ssh_retained"])
        stops = [call["argv"] for call in runner.calls if call["argv"][-1] == "stop"]
        self.assertIn([str(self.root / "etc/init.d/nx-e5"), "stop"], stops)
        self.assertTrue(all(
            not any(part in ("reboot", "poweroff", "dropbear", "usb0") for part in call["argv"])
            for call in runner.calls
        ))
        self.assertFalse((self.root / "proc/201/comm").exists())
        self.assertTrue((self.root / "sys/class/net/usb0/carrier").exists())
        self.assertTrue((self.root / "proc/net/tcp").exists())

    def test_stop_fallback_signals_only_known_graphics_processes(self):
        self.config = runtime.RecoveryConfig(
            **{
                **self.config.__dict__,
                "touch_timeout": 1.0,
            }
        )
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_process(self.root, 300, "dropbear")
            return None

        signaled = []

        def fake_signal(pid, sig):
            signaled.append((pid, sig))
            if sig == runtime.signal.SIGTERM:
                remove_tree(self.root / f"proc/{pid}")

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
            signal_process=fake_signal,
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(
            sorted(pid for pid, sig in signaled if sig == runtime.signal.SIGTERM),
            [201, 202],
        )
        fallback = result["stop"]["process_fallback"]
        self.assertEqual(fallback["remaining"], [])
        self.assertTrue(all(item["name"] in ("cage", "cog") for item in fallback["signaled"]))
        self.assertNotIn(300, [pid for pid, sig in signaled])

    def test_offline_sysroot_never_signals_host_processes_without_injection(self):
        self.config = runtime.RecoveryConfig(
            **{
                **self.config.__dict__,
                "touch_timeout": 1.0,
            }
        )
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
            return None

        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(handle),
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        fallback = result["stop"]["process_fallback"]
        self.assertEqual(fallback["fallback_skipped"], "offline sysroot")
        self.assertEqual(
            sorted(item["pid"] for item in fallback["remaining"]),
            [201, 202],
        )

    def test_total_timeout_caps_touch_wait(self):
        self.config = runtime.RecoveryConfig(
            **{
                **self.config.__dict__,
                "total_timeout": 5.0,
                "touch_timeout": 30.0,
            }
        )
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
            elif call["argv"][-1] == "stop":
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
            return None

        clock = FakeClock()
        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(handle),
            clock=clock,
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_timeout")
        self.assertAlmostEqual(clock.now - 100.0, 5.0, delta=0.51)

    def test_management_loss_during_health_fails_and_stops_graphics(self):
        self.config = runtime.RecoveryConfig(
            **{
                **self.config.__dict__,
                "touch_timeout": 1.0,
            }
        )
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
                set_management(self.root, ssh=False)
            elif call["argv"][-1] == "stop":
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
            return None

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_timeout")
        self.assertIn("ssh", result["detail"])
        self.assertFalse(result["ssh_retained"])
        self.assertTrue(any(call["argv"][-1] == "stop" for call in runner.calls))

    def test_unexpected_runtime_error_still_stops_graphics_and_keeps_ssh(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                raise RuntimeError("simulated start fault")
            if call["argv"][-1] == "stop":
                return runtime.CommandResult(0)
            return None

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
            signal_process=lambda pid, sig: None,
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "runtime_error")
        self.assertIn("simulated start fault", result["detail"])
        self.assertTrue(result["ssh_retained"])
        stops = [call for call in runner.calls if call["argv"][-1] == "stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["argv"][0], str(self.root / "etc/init.d/nx-e5"))

    def test_legacy_graphics_is_stopped_before_selected_service_starts(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-display", "#!/bin/sh\n")
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
            return None

        runner = FakeRunner(handle)
        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "success")
        self.assertEqual(
            [call["argv"] for call in runner.calls],
            [
                [str(self.root / "etc/init.d/nx-display"), "stop"],
                [str(self.root / "etc/init.d/nx-e5"), "start"],
            ],
        )

    def test_missing_graphics_service_is_a_clean_failure(self):
        self.prepare_display()
        mark_modules_loaded(self.root)
        runner = FakeRunner()

        result = runtime.run_recovery(
            self.config,
            runner=runner,
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "graphics_service_missing")
        self.assertEqual(runner.calls, [])
        self.assertTrue(result["ssh_retained"])

    def test_already_running_instance_is_rejected(self):
        self.state.mkdir(parents=True)
        (self.state / "run.lock").mkdir()
        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(),
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "busy")
        self.assertFalse((self.state / "status.json").exists())

    def test_lock_is_released_for_a_later_run(self):
        self.state.mkdir(parents=True)
        first = runtime._acquire_lock(self.state)
        try:
            with self.assertRaises(BlockingIOError):
                runtime._acquire_lock(self.state)
        finally:
            runtime._release_lock(self.state, first)
        second = runtime._acquire_lock(self.state)
        runtime._release_lock(self.state, second)

    def test_touch_fd_owned_by_cog_does_not_satisfy_cage(self):
        set_management(self.root)
        set_connector(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root, cage_fd=False)
                write_text(self.root, "proc/201/fd/3", "/tmp/event2\n")
                write_text(self.root, "proc/202/fd/9", "/dev/input/event2\n")
            elif call["argv"][-1] == "stop":
                remove_tree(self.root / "proc/201")
                remove_tree(self.root / "proc/202")
            return None

        result = runtime.run_recovery(
            self.config,
            runner=FakeRunner(handle),
            clock=FakeClock(),
            query=lambda *args: (True, "ok"),
        )
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "health_timeout")
        self.assertFalse(result["health"]["touch"]["cage_owns_fd"])

    def test_config_from_environment_validates_bounds_and_override(self):
        config = runtime.RecoveryConfig.from_environment(
            {
                "NX_SCREEN_RECOVERY_GRAPHICS_SERVICE": "nx-e5",
                "NX_SCREEN_RECOVERY_TOTAL_TIMEOUT": "80",
                "NX_SCREEN_RECOVERY_CONFIRMATIONS": "3",
            },
            sysroot=Path("/tmp/sysroot"),
            state_dir=Path("/tmp/state"),
        )
        self.assertEqual(config.graphics_service_override, "nx-e5")
        self.assertEqual(config.total_timeout, 80.0)
        self.assertEqual(config.health_confirmations, 3)
        with self.assertRaises(runtime.RecoveryError):
            runtime.RecoveryConfig.from_environment(
                {"NX_SCREEN_RECOVERY_GRAPHICS_SERVICE": "dropbear"},
                sysroot=self.root,
                state_dir=self.state,
            )
        with self.assertRaises(runtime.RecoveryError):
            runtime.RecoveryConfig.from_environment(
                {"NX_SCREEN_RECOVERY_TOTAL_TIMEOUT": "nan"},
                sysroot=self.root,
                state_dir=self.state,
            )

    def test_cli_run_then_status_round_trip(self):
        set_management(self.root)
        set_connector(self.root)
        mark_modules_loaded(self.root)
        write_text(self.root, "etc/init.d/nx-e5", "#!/bin/sh\n")

        def handle(call):
            if command_equals(call, "nx-e5", "start"):
                add_process(self.root, 201, "cage")
                add_process(self.root, 202, "cog")
                add_touch(self.root)
            return None

        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(stdout):
            code = runtime.main(
                [
                    "run",
                    "--sysroot",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                ],
                runner=FakeRunner(handle),
                clock=FakeClock(),
                query=lambda *args: (True, "ok"),
                signal_process=lambda pid, sig: None,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["outcome"], "success")

        status_out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(status_out):
            self.assertEqual(
                runtime.main(["status", "--state-dir", str(self.state)]),
                0,
            )
        self.assertEqual(
            json.loads(status_out.getvalue())["outcome"],
            "success",
        )

        stderr = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"NX_SCREEN_RECOVERY_TOTAL_TIMEOUT": "nan"},
            clear=True,
        ), redirect_stderr(stderr):
            self.assertEqual(
                runtime.main(
                    [
                        "run",
                        "--sysroot",
                        str(self.root),
                        "--state-dir",
                        str(self.state),
                    ],
                    runner=FakeRunner(),
                    clock=FakeClock(),
                    query=lambda *args: (True, "ok"),
                ),
                2,
            )
        self.assertIn("configuration error", stderr.getvalue())


class CommandAndDrmSafetyTests(unittest.TestCase):
    def test_posix_flock_lock_blocks_until_descriptor_closes(self):
        class FakeFcntl:
            LOCK_EX = 2
            LOCK_NB = 4

            def __init__(self):
                self.locked = None

            def flock(self, descriptor, operation):
                self.assertion = (descriptor, operation)
                if self.locked is not None:
                    raise BlockingIOError(errno.EAGAIN, "locked")
                self.locked = descriptor

        fake = FakeFcntl()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)

            def close(descriptor):
                if fake.locked == descriptor:
                    fake.locked = None

            with mock.patch.object(runtime, "_fcntl", fake), \
                 mock.patch.object(
                     runtime.os, "open", side_effect=[41, 42, 43]
                 ), \
                 mock.patch.object(runtime.os, "close", side_effect=close) as closed, \
                 mock.patch.object(runtime.os, "ftruncate"), \
                 mock.patch.object(runtime.os, "write"):
                first = runtime._acquire_lock(state)
                self.assertEqual(first, 41)
                self.assertEqual(fake.assertion, (41, 6))
                with self.assertRaises(BlockingIOError):
                    runtime._acquire_lock(state)
                runtime._release_lock(state, first)
                closed.assert_called_with(41)
                second = runtime._acquire_lock(state)
                self.assertEqual(second, 43)
                runtime._release_lock(state, second)

    def test_reboot_commands_are_rejected_before_execution(self):
        for command in (
            ["reboot"],
            ["/sbin/poweroff"],
            ["sh", "-c", "reboot"],
            ["/etc/init.d/foo", "halt"],
        ):
            with self.subTest(command=command):
                self.assertTrue(runtime.forbidden_reboot_command(command))
                with mock.patch.object(subprocess, "run") as run:
                    with self.assertRaises(runtime.ForbiddenRebootCommand):
                        runtime.CommandRunner().run(command, timeout=1)
                    run.assert_not_called()
        self.assertFalse(
            runtime.forbidden_reboot_command(
                ["/etc/init.d/nx-e5", "stop"]
            )
        )

    def test_module_unload_commands_are_rejected_before_execution(self):
        for command in (
            ["rmmod", "sprd_drm"],
            ["/sbin/rmmod", "sprd-drm"],
            ["busybox", "rmmod", "sprd_drm"],
            ["modprobe", "-r", "sprd_drm"],
            ["/sbin/modprobe", "--remove", "sprd_drm"],
            ["modprobe", "-dr", "sprd_drm"],
            ["modprobe", "-f", "-r", "sprd_drm"],
            ["busybox", "modprobe", "--remove", "sprd_drm"],
            ["delete_module", "sprd_drm"],
        ):
            with self.subTest(command=command):
                self.assertTrue(runtime.forbidden_module_unload_command(command))
                with mock.patch.object(subprocess, "run") as run:
                    with self.assertRaises(
                        runtime.ForbiddenModuleUnloadCommand
                    ):
                        runtime.CommandRunner().run(command, timeout=1)
                    run.assert_not_called()
        for command in (
            ["modprobe", "sprd_vpu_pw_domain"],
            ["modprobe", "sprd_drm"],
            ["modprobe", "-v", "sprd_drm"],
            ["modprobe", "--first-time", "sprd_drm"],
            ["/etc/init.d/nx-e5", "stop"],
        ):
            with self.subTest(allowed=command):
                self.assertFalse(
                    runtime.forbidden_module_unload_command(command)
                )

    def test_loaded_display_modules_are_never_reloaded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            root.mkdir()
            mark_modules_loaded(root)
            config = runtime.RecoveryConfig(
                sysroot=root,
                state_dir=Path(temporary) / "state",
            )
            clock = FakeClock()
            recorder = runtime.StateRecorder(config, clock)
            runner = FakeRunner()
            ok, results, error = runtime.ensure_modules(
                config,
                runner,
                clock,
                clock.monotonic() + 10.0,
                recorder,
            )
            self.assertTrue(ok)
            self.assertEqual(error, "")
            self.assertEqual(runner.calls, [])
            self.assertEqual(
                [item["action"] for item in results],
                ["already_loaded", "already_loaded"],
            )

    def test_direct_getconnector_is_read_only_and_frees_resources(self):
        class Function:
            def __init__(self, callback):
                self.callback = callback
                self.argtypes = None
                self.restype = None

            def __call__(self, *args):
                return self.callback(*args)

        class Library:
            def __init__(self, pointer):
                self.get_calls = []
                self.free_calls = []
                self.pointer = pointer
                self.drmModeGetConnector = Function(self.get)
                self.drmModeFreeConnector = Function(self.free)

            def get(self, fd, ident):
                self.get_calls.append((fd, ident))
                return self.pointer

            def free(self, pointer):
                self.free_calls.append(pointer)

        for pointer in (42, None):
            library = Library(pointer)
            with mock.patch.object(ctypes, "CDLL", return_value=library), \
                 mock.patch.object(ctypes, "set_errno"), \
                 mock.patch.object(ctypes, "get_errno", return_value=errno.EINVAL), \
                 mock.patch.object(runtime.os, "open", return_value=6) as opened, \
                 mock.patch.object(runtime.os, "close") as closed:
                if pointer:
                    runtime.query_drm_direct(
                        "/dev/dri/card0", 17, "/usr/lib/libdrm.so.2"
                    )
                else:
                    with self.assertRaises(OSError):
                        runtime.query_drm_direct(
                            "/dev/dri/card0", 17, "/usr/lib/libdrm.so.2"
                        )
                self.assertEqual(library.get_calls, [(6, 17)])
                self.assertEqual(library.free_calls, [42] if pointer else [])
                opened.assert_called_once_with(
                    "/dev/dri/card0",
                    runtime.os.O_RDWR | getattr(runtime.os, "O_CLOEXEC", 0),
                )
                closed.assert_called_once_with(6)

    def test_drm_query_validates_card_name_and_connector_id(self):
        for path, ident in (
            ("/dev/dri/../../etc/passwd", 17),
            ("/dev/dri/renderD128", 17),
            ("/dev/dri/card0", 0),
            ("/dev/dri/card0", 2**32),
        ):
            with self.subTest(path=path, ident=ident):
                with self.assertRaises(runtime.RecoveryError):
                    runtime.query_drm_direct(path, ident, "libdrm.so.2")

    def test_query_child_is_bounded_and_uses_no_shell(self):
        completed = subprocess.CompletedProcess([], 0, "ok", "")
        with mock.patch.object(subprocess, "run", return_value=completed) as run:
            ok, detail = runtime.query_drm_via_child(
                Path("/dev/dri/card0"),
                17,
                timeout=3.0,
                script_path=Path("/usr/libexec/nx302j/screen-recovery"),
                python="/usr/bin/python3",
            )
        self.assertTrue(ok)
        self.assertIn("completed", detail)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            [
                "/usr/bin/python3",
                "-B",
                "/usr/libexec/nx302j/screen-recovery",
                "_drm-query",
                "/dev/dri/card0",
                "17",
            ],
        )
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["timeout"], 3.0)

        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["probe"], 3.0),
        ):
            ok, detail = runtime.query_drm_via_child(
                Path("/dev/dri/card0"),
                17,
                timeout=3.0,
            )
        self.assertFalse(ok)
        self.assertIn("timed out", detail)


if __name__ == "__main__":
    unittest.main()
