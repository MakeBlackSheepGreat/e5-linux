#!/usr/bin/env python3
"""Fail-closed backend for the NX302J screen notification test."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Mapping


SCHEMA_VERSION = 1
DEFAULT_ROOT = Path("/")
DEFAULT_SMS_NOTIFY = Path("/usr/bin/e5-sms-notify")
DEFAULT_VOLUME_SERVICE = Path("/usr/libexec/e5-volume")
NOTIFY_TEST_TIMEOUT = 15
OUTPUT_LIMIT = 400
CHANNEL_NAMES = {"vibrate": "震动", "sound": "提示音"}
SAFE_ENV = {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
}
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class NotifyBackendError(RuntimeError):
    pass


def _load_default_settings() -> Any:
    try:
        return importlib.import_module("nxupstream")
    except ImportError as error:
        raise NotifyBackendError("nxupstream module unavailable") from error


def _read_text(path: Path) -> str:
    try:
        if path.is_file() and not path.is_symlink():
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return ""


def _resolve_path(path: Path, root: Path) -> Path:
    if root == DEFAULT_ROOT:
        return path
    try:
        path.relative_to(root)
        return path
    except ValueError:
        parts = path.parts[1:] if path.anchor else path.parts
        return root.joinpath(*parts)


def _service_present(path: Path, root: Path = DEFAULT_ROOT) -> bool:
    target = _resolve_path(path, root)
    try:
        return target.is_file()
    except OSError:
        return False


def _file_exists(path: Path, root: Path = DEFAULT_ROOT) -> bool:
    target = _resolve_path(path, root)
    try:
        return target.is_file()
    except OSError:
        return False


def _clean_output(value: Any) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8", "replace")
    elif value is None:
        text = ""
    else:
        text = str(value)
    text = _ANSI_RE.sub("", text).replace("\x00", "")
    text = " ".join(text.split())
    if len(text) > OUTPUT_LIMIT:
        return text[: OUTPUT_LIMIT - 3] + "..."
    return text


def _base_response() -> dict[str, Any]:
    return {
        "physical_verified": False,
        "verified": False,
    }


class NotifyController:
    def __init__(
        self,
        *,
        settings: Any | None = None,
        runner: Callable[..., Any] = subprocess.run,
        root: Path | str = DEFAULT_ROOT,
        sms_notify: Path | str | None = None,
        timeout: int = NOTIFY_TEST_TIMEOUT,
    ) -> None:
        self.settings = settings if settings is not None else _load_default_settings()
        self.runner = runner
        self.root = Path(root)
        configured = getattr(self.settings, "SMS_NOTIFY", DEFAULT_SMS_NOTIFY)
        self.sms_notify = Path(sms_notify if sms_notify is not None else configured)
        self.timeout = max(1, min(int(timeout), 30))

    def _path_in_root(self, path: Path) -> Path:
        return _resolve_path(path, self.root)

    def _capability_payload(
        self, preferences: Mapping[str, bool] | None = None
    ) -> dict[str, Any]:
        try:
            payload = self.settings.notify_capabilities(preferences)
        except Exception as error:
            raise NotifyBackendError("capability probe failed") from error
        if not isinstance(payload, dict):
            raise NotifyBackendError("capability probe returned invalid data")
        for key in ("sound", "vibrate", "test", "preferences"):
            if key not in payload:
                raise NotifyBackendError(f"capability probe omitted {key}")
        if not isinstance(payload["sound"], dict):
            raise NotifyBackendError("invalid sound capability")
        if not isinstance(payload["vibrate"], dict):
            raise NotifyBackendError("invalid vibration capability")
        if not isinstance(payload["preferences"], dict):
            raise NotifyBackendError("invalid notification preferences")
        return payload

    def _vibrator_diagnostic(
        self, capability: Mapping[str, Any]
    ) -> dict[str, Any]:
        input_node = capability.get("input_node")
        ff_value = ""
        if isinstance(input_node, str) and input_node:
            ff_path = (
                self.root
                / "sys/class/input"
                / input_node
                / "device/capabilities/ff"
            )
            ff_value = _read_text(ff_path).strip()
        return {
            "available": bool(capability.get("available")),
            "state": capability.get("state"),
            "input_node": input_node,
            "dev_node": capability.get("dev_node"),
            "force_feedback": bool(ff_value),
            "ff_capabilities": ff_value or None,
        }

    def _hci_diagnostic(self) -> dict[str, Any]:
        hci = self.root / "sys/class/bluetooth/hci0"
        present = hci.exists() or hci.is_symlink()
        address = _read_text(hci / "address").strip() or None
        name = _read_text(hci / "name").strip() or None
        return {
            "sysfs_present": present,
            "address": address,
            "name": name,
            "controller_identified": bool(address),
        }

    def _buzzer_diagnostic(
        self, sound: Mapping[str, Any]
    ) -> dict[str, Any]:
        volume_path = self._path_in_root(DEFAULT_VOLUME_SERVICE)
        volume_text = _read_text(volume_path)
        beep_file = _file_exists(Path("/usr/share/e5/beep.wav"), self.root)
        volume_beep = (
            "play FILE|beep" in volume_text
            and re.search(r'case\s+"\$f"\s+in\s+beep\)', volume_text)
            is not None
        )
        real_audio = bool(sound.get("available")) and bool(
            sound.get("hardware_available")
        )
        if volume_beep and beep_file and real_audio:
            reason = None
        elif not volume_beep:
            reason = "dedicated buzzer surface unavailable"
        elif not beep_file:
            reason = "beep asset unavailable"
        else:
            reason = "real audio output hardware unavailable"
        return {
            "dedicated_pwm_buzzer": False,
            "volume_beep_surface": volume_beep,
            "beep_asset": beep_file,
            "available": reason is None,
            "reason": reason,
        }

    def diagnostics(
        self, capabilities: Mapping[str, Any]
    ) -> dict[str, Any]:
        sound = capabilities["sound"]
        vibrate = capabilities["vibrate"]
        return {
            "hci0": self._hci_diagnostic(),
            "vibrator": self._vibrator_diagnostic(vibrate),
            "buzzer": self._buzzer_diagnostic(sound),
            "sms_notify_service": _service_present(
                self.sms_notify, self.root
            ),
            "notification_sound_service": _file_exists(
                Path("/usr/libexec/e5-notification-sound"), self.root
            ),
            "volume_service": _file_exists(
                DEFAULT_VOLUME_SERVICE, self.root
            ),
        }

    def _test_status(
        self, capabilities: Mapping[str, Any]
    ) -> dict[str, Any]:
        preferences = capabilities["preferences"]
        enabled = [
            key
            for key in ("vibrate", "sound")
            if preferences.get(key) is True
        ]
        blocked = [
            key
            for key in enabled
            if not bool(capabilities[key].get("available"))
        ]
        sms_service = _service_present(self.sms_notify, self.root)
        if not enabled:
            error = "notification_channels_disabled"
            reason = "短信震动和提示音均已关闭"
        elif blocked:
            error = "notification_hardware_unavailable"
            reason = "；".join(
                f"{CHANNEL_NAMES[key]}不可用：{capabilities[key].get('reason') or '原因未知'}"
                for key in blocked
            )
        elif not sms_service:
            error = "sms_notify_service_unavailable"
            reason = "缺少上游 e5-sms-notify 服务"
        else:
            error = None
            reason = None

        can_test = error is None
        if can_test:
            if enabled == ["vibrate", "sound"]:
                label = "测试短信提醒"
            elif enabled == ["vibrate"]:
                label = "测试短信震动"
            else:
                label = "测试短信提示音"
            note = "将限时直接运行上游测试入口"
            note += "；软件无法确认实际出声或体感"
        else:
            label = "测试短信提醒"
            note = reason
        return {
            "available": can_test,
            "can_test": can_test,
            "error": error,
            "reason": reason,
            "label": label,
            "note": note,
            "channels": enabled if can_test else [],
            "blocked": blocked,
            "service_available": sms_service,
        }

    def capabilities(
        self, preferences: Mapping[str, bool] | None = None
    ) -> dict[str, Any]:
        payload = self._capability_payload(preferences)
        payload["test"] = self._test_status(payload)
        payload["diagnostics"] = self.diagnostics(payload)
        payload["schema_version"] = SCHEMA_VERSION
        return payload

    def view(self) -> dict[str, Any]:
        try:
            result = self.settings.get("/api/settings/notify")
        except Exception as error:
            raise NotifyBackendError("notification view failed") from error
        if not isinstance(result, dict) or not isinstance(
            result.get("items"), list
        ):
            raise NotifyBackendError("notification view returned invalid data")
        capabilities = self.capabilities()
        test = capabilities["test"]
        if test["can_test"]:
            test_item = {
                "id": "test",
                "type": "action",
                "label": test["label"],
                "note": test["note"],
            }
        else:
            test_item = {
                "id": "test",
                "type": "info",
                "label": test["label"],
                "value": "不可用",
                "note": test["note"],
                "error": test["error"],
            }
        copied = dict(result)
        copied["items"] = [
            dict(item) for item in result["items"] if item.get("id") != "test"
        ]
        copied["items"].append(test_item)
        copied["diagnostics"] = capabilities["diagnostics"]
        copied["schema_version"] = SCHEMA_VERSION
        return copied

    def _hardware_errors(
        self, capabilities: Mapping[str, Any]
    ) -> dict[str, str]:
        errors = {}
        for key in ("sound", "vibrate"):
            if not bool(capabilities[key].get("available")):
                errors[key] = "notification_hardware_unavailable"
        if not _service_present(self.sms_notify, self.root):
            errors["test"] = "sms_notify_service_unavailable"
        return errors

    def _post_test(self) -> tuple[int, dict[str, Any]]:
        capabilities = self.capabilities()
        status = capabilities["test"]
        hardware_errors = self._hardware_errors(capabilities)
        unavailable = [
            key
            for key in ("sound", "vibrate")
            if key in hardware_errors
        ]
        common = {
            **_base_response(),
            "sound_available": bool(capabilities["sound"].get("available")),
            "vibrate_available": bool(
                capabilities["vibrate"].get("available")
            ),
            "hardware_unavailable_channels": unavailable,
            "channel_errors": hardware_errors,
            "diagnostics": capabilities["diagnostics"],
        }
        if not status["can_test"]:
            return 503, {
                "ok": False,
                "error": status["error"],
                "detail": status["reason"],
                "requested_channels": [],
                "unavailable_channels": status["blocked"],
                **common,
            }

        channels = list(status["channels"])
        try:
            result = self.runner(
                [str(self.sms_notify), "test"],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
                env=dict(SAFE_ENV),
            )
        except subprocess.TimeoutExpired as error:
            stdout = _clean_output(
                getattr(error, "stdout", getattr(error, "output", None))
            )
            stderr = _clean_output(getattr(error, "stderr", None))
            detail = f"测试入口超过 {self.timeout} 秒未结束"
            output = stderr or stdout
            if output:
                detail += f"：{output}"
            return 503, {
                "ok": False,
                "error": "native_test_timeout",
                "detail": detail,
                "timed_out": True,
                "timeout": self.timeout,
                "returncode": None,
                "stdout": stdout,
                "stderr": stderr,
                "requested_channels": [],
                "unavailable_channels": [],
                **common,
            }
        except FileNotFoundError as error:
            return 503, {
                "ok": False,
                "error": "sms_notify_service_unavailable",
                "detail": f"无法执行测试入口：{error}",
                "returncode": None,
                "requested_channels": [],
                "unavailable_channels": [],
                **common,
            }
        except (OSError, subprocess.SubprocessError) as error:
            return 503, {
                "ok": False,
                "error": "native_test_failed",
                "detail": f"无法执行测试入口：{error}",
                "returncode": None,
                "requested_channels": [],
                "unavailable_channels": [],
                **common,
            }

        returncode = getattr(result, "returncode", None)
        stdout = _clean_output(getattr(result, "stdout", None))
        stderr = _clean_output(getattr(result, "stderr", None))
        if not isinstance(returncode, int) or isinstance(returncode, bool):
            detail = "测试入口未返回有效退出码"
            output = stderr or stdout
            if output:
                detail += f"：{output}"
            return 503, {
                "ok": False,
                "error": "native_test_failed",
                "detail": detail,
                "timed_out": False,
                "returncode": None,
                "stdout": stdout,
                "stderr": stderr,
                "requested_channels": [],
                "unavailable_channels": [],
                **common,
            }
        if returncode != 0:
            detail = f"测试入口退出码 {returncode}"
            output = stderr or stdout
            if output:
                detail += f"：{output}"
            return 503, {
                "ok": False,
                "error": "native_test_failed",
                "detail": detail,
                "timed_out": False,
                "returncode": returncode,
                "stdout": stdout,
                "stderr": stderr,
                "requested_channels": [],
                "unavailable_channels": [],
                **common,
            }
        return 200, {
            "ok": True,
            "accepted": True,
            "status": "executed",
            "timed_out": False,
            "returncode": 0,
            "requested_channels": channels,
            "unavailable_channels": [],
            "stdout": stdout,
            "stderr": stderr,
            "note": "测试入口退出码 0；软件无法确认实际出声或体感",
            **common,
        }

    def post(self, body: Any) -> tuple[int, dict[str, Any]]:
        if body == {"id": "test"}:
            return self._post_test()
        try:
            result = self.settings.post("/api/settings/notify", body)
        except Exception as error:
            raise NotifyBackendError("notification update failed") from error
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or not isinstance(result[0], int)
            or not isinstance(result[1], dict)
        ):
            raise NotifyBackendError("notification update returned invalid data")
        return result


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

