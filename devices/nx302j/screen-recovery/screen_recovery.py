#!/usr/bin/python3
# NX302J_SCREEN_RECOVERY_RUNTIME_V1
"""Bounded NX302J display recovery with USB NCM/SSH kept outside graphics control.

The runtime is intentionally self-contained and uses only the Python standard
library.  System paths, command execution, clocks, and the DRM query are
injectable so the complete policy can be exercised offline without touching a
device.
"""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - exercised on non-POSIX hosts
    _fcntl = None
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
from typing import Callable, Mapping, Optional, Sequence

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



RUNTIME_MARKER = "# NX302J_SCREEN_RECOVERY_RUNTIME_V1"
PROFILE = "nx302j"
EXPECTED_MODE = "720x1612"
TOUCH_NAME = "omnivision_tcm_touch"
DSI_NAME = re.compile(r"^(card[0-9]+)-DSI-([0-9]+)$", re.ASCII)
CARD_NAME = re.compile(r"^card[0-9]+$", re.ASCII)
MODULES = ("sprd_vpu_pw_domain", "sprd_drm")
GRAPHICS_SERVICES = ("nx-e5", "e5-infoscreen", "nx-session")
LEGACY_GRAPHICS_SERVICES = ("nx-display",)
GRAPHICS_PROCESS_NAMES = frozenset(
    ("cage", "cog", "WPEWebProcess", "WPENetworkProce")
)
FORBIDDEN_REBOOT_COMMANDS = frozenset(("reboot", "poweroff", "halt", "shutdown"))
FORBIDDEN_MODULE_UNLOAD_COMMANDS = frozenset(("rmmod", "delete_module"))
HEALTH_MARKER_MAGIC = "NX302J_SCREEN_RECOVERY_HEALTH_OK_V1"
HEALTH_MARKER_PATH = "/run/.trial-guard/health-ok"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
MAX_PROCESS_FALLBACK_SECONDS = 2.0
LIBDRM_CANDIDATES = (
    "/usr/lib/libdrm.so.2",
    "/opt/nx-e5/usr/lib/libdrm.so.2",
    "libdrm.so.2",
)
DEFAULT_QUERY_TIMEOUT = 3.0
DEFAULT_QUERY_RETRY = 2.0
DEFAULT_LOG_WINDOW = 120.0
KERNEL_LOG_MAX_BYTES = 2 * 1024 * 1024
KERNEL_LOG_MAX_RECORDS = 8192
TRANSIENT_DISPLAY_FAULT_CATEGORIES = frozenset((
    "dphy", "te", "esd", "underflow", "dsi_fifo",
))
ESD_RECOVERY_END_MARKER = "esd recovery end"
MAX_COMMAND_OUTPUT = 2048
DMESG_TIME = re.compile(r"^(?:<\d+>)?\[\s*(\d+(?:\.\d+)?)\]\s*(.*)$")
KMSG_RECORD = re.compile(r"^(\d+),(\d+),(\d+),[-+A-Za-z0-9]*;(.*)$")


class RecoveryError(ValueError):
    """Configuration or execution safety check failed."""


class ForbiddenRebootCommand(RecoveryError):
    """A command could power-cycle or reboot the phone."""


class ForbiddenModuleUnloadCommand(RecoveryError):
    """A command could unload a live display module."""


class HealthMarkerError(RecoveryError):
    """The bounded trial health lease could not be maintained safely."""


@dataclass(frozen=True)
class RecoveryConfig:
    sysroot: Path = Path("/")
    state_dir: Path = Path("/run/nx302j-screen-recovery")
    management_timeout: float = 25.0
    module_timeout: float = 6.0
    display_timeout: float = 20.0
    service_timeout: float = 10.0
    touch_timeout: float = 45.0
    total_timeout: float = 105.0
    poll_interval: float = 0.5
    query_timeout: float = DEFAULT_QUERY_TIMEOUT
    query_retry: float = DEFAULT_QUERY_RETRY
    log_window_seconds: float = DEFAULT_LOG_WINDOW
    health_confirmations: int = 2
    expected_mode: str = EXPECTED_MODE
    graphics_service_override: Optional[str] = None

    @classmethod
    def from_environment(
        cls,
        environ: Optional[Mapping[str, str]] = None,
        *,
        sysroot: Optional[Path] = None,
        state_dir: Optional[Path] = None,
    ) -> "RecoveryConfig":
        env = os.environ if environ is None else environ

        def seconds(name: str, default: float, low: float, high: float) -> float:
            raw = env.get(name)
            if raw is None or raw == "":
                return default
            try:
                value = float(raw)
            except ValueError as error:
                raise RecoveryError(f"{name} must be a number") from error
            if not math.isfinite(value) or not low <= value <= high:
                raise RecoveryError(f"{name} must be between {low} and {high}")
            return value

        confirmations_raw = env.get("NX_SCREEN_RECOVERY_CONFIRMATIONS", "2")
        try:
            confirmations = int(confirmations_raw)
        except ValueError as error:
            raise RecoveryError(
                "NX_SCREEN_RECOVERY_CONFIRMATIONS must be an integer"
            ) from error
        if not 1 <= confirmations <= 10:
            raise RecoveryError(
                "NX_SCREEN_RECOVERY_CONFIRMATIONS must be between 1 and 10"
            )

        configured_root = sysroot or Path(
            env.get("NX_SCREEN_RECOVERY_SYSROOT", "/")
        )
        configured_state = state_dir or Path(
            env.get(
                "NX_SCREEN_RECOVERY_STATE_DIR",
                "/run/nx302j-screen-recovery",
            )
        )
        override = env.get("NX_SCREEN_RECOVERY_GRAPHICS_SERVICE") or None
        if override is not None and override not in GRAPHICS_SERVICES:
            raise RecoveryError(
                "NX_SCREEN_RECOVERY_GRAPHICS_SERVICE is not an allowed service"
            )

        return cls(
            sysroot=configured_root,
            state_dir=configured_state,
            management_timeout=seconds(
                "NX_SCREEN_RECOVERY_MANAGEMENT_TIMEOUT", 25.0, 0.01, 300.0
            ),
            module_timeout=seconds(
                "NX_SCREEN_RECOVERY_MODULE_TIMEOUT", 6.0, 0.01, 60.0
            ),
            display_timeout=seconds(
                "NX_SCREEN_RECOVERY_DISPLAY_TIMEOUT", 20.0, 0.01, 180.0
            ),
            service_timeout=seconds(
                "NX_SCREEN_RECOVERY_SERVICE_TIMEOUT", 10.0, 0.01, 60.0
            ),
            touch_timeout=seconds(
                "NX_SCREEN_RECOVERY_TOUCH_TIMEOUT", 45.0, 0.01, 240.0
            ),
            total_timeout=seconds(
                "NX_SCREEN_RECOVERY_TOTAL_TIMEOUT", 105.0, 0.05, 600.0
            ),
            poll_interval=seconds(
                "NX_SCREEN_RECOVERY_POLL_INTERVAL", 0.5, 0.01, 10.0
            ),
            query_timeout=seconds(
                "NX_SCREEN_RECOVERY_QUERY_TIMEOUT", DEFAULT_QUERY_TIMEOUT, 0.1, 15.0
            ),
            query_retry=seconds(
                "NX_SCREEN_RECOVERY_QUERY_RETRY", DEFAULT_QUERY_RETRY, 0.1, 30.0
            ),
            log_window_seconds=seconds(
                "NX_SCREEN_RECOVERY_LOG_WINDOW", DEFAULT_LOG_WINDOW, 1.0, 3600.0
            ),
            health_confirmations=confirmations,
            expected_mode=EXPECTED_MODE,
            graphics_service_override=override,
        )


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


def _clip(text: object) -> str:
    if text is None:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return str(text)[-MAX_COMMAND_OUTPUT:]


def forbidden_reboot_command(argv: Sequence[str]) -> bool:
    if not argv:
        return True
    names = []
    for token in argv:
        lowered = str(token).strip().lower()
        base = re.split(r"[/\\]", lowered)[-1]
        names.append(base)
    if names[0] in FORBIDDEN_REBOOT_COMMANDS:
        return True
    return any(name in FORBIDDEN_REBOOT_COMMANDS for name in names[1:])


def forbidden_module_unload_command(argv: Sequence[str]) -> bool:
    """Reject rmmod and modprobe remove forms before process execution."""
    if not argv:
        return False
    tokens = [str(token) for token in argv]
    for index, token in enumerate(tokens):
        base = re.split(r"[/\\]", token.strip().lower())[-1]
        if base in FORBIDDEN_MODULE_UNLOAD_COMMANDS:
            return True
        if base != "modprobe":
            continue
        for argument in tokens[index + 1:]:
            option = argument.strip().lower()
            if option == "--":
                break
            if option.startswith("--remove"):
                return True
            if (
                option.startswith("-")
                and not option.startswith("--")
                and "r" in option[1:]
            ):
                return True
    return False


class CommandRunner:
    """Run fixed direct argv commands with a timeout and no shell."""

    def run(
        self,
        argv: Sequence[str],
        timeout: float,
        env: Optional[Mapping[str, str]] = None,
    ) -> CommandResult:
        command = [str(part) for part in argv]
        if forbidden_reboot_command(command):
            raise ForbiddenRebootCommand("reboot/poweroff commands are forbidden")
        if forbidden_module_unload_command(command):
            raise ForbiddenModuleUnloadCommand(
                "module unload commands are forbidden"
            )
        if timeout <= 0:
            return CommandResult(124, timed_out=True, stderr="timeout budget exhausted")
        try:
            result = subprocess.run(
                command,
                shell=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                env=None if env is None else dict(env),
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            return CommandResult(
                124,
                _clip(error.stdout),
                _clip(error.stderr or "command timed out"),
                True,
            )
        except OSError as error:
            return CommandResult(
                127,
                "",
                _clip(str(error)),
                False,
            )
        return CommandResult(
            result.returncode,
            _clip(result.stdout),
            _clip(result.stderr),
            False,
        )


def rooted(root: Path, absolute: str) -> Path:
    return Path(root).joinpath(absolute.lstrip("/"))


def read_text(path: Path, limit: int = 65536) -> str:
    try:
        with Path(path).open("rb") as stream:
            return stream.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def read_trimmed(path: Path, limit: int = 4096) -> str:
    return read_text(path, limit).strip()


def _read_boot_id(config: RecoveryConfig) -> str:
    value = read_trimmed(rooted(config.sysroot, BOOT_ID_PATH), 128)
    if not value or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", value) is None:
        return ""
    return value


def _health_marker_path(config: RecoveryConfig) -> Path:
    return rooted(config.sysroot, HEALTH_MARKER_PATH)


def _ensure_health_marker_dir(path: Path) -> None:
    parent = path.parent
    try:
        info = os.lstat(parent)
    except FileNotFoundError:
        try:
            parent.mkdir(mode=0o755, parents=True)
            info = os.lstat(parent)
        except OSError as error:
            raise HealthMarkerError(
                f"cannot create health marker directory: {error}"
            ) from error
    except OSError as error:
        raise HealthMarkerError(
            f"cannot inspect health marker directory: {error}"
        ) from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise HealthMarkerError(
            "health marker directory must be a real directory"
        )


def _clear_health_marker(config: RecoveryConfig) -> bool:
    path = _health_marker_path(config)
    parent = path.parent
    try:
        parent_info = os.lstat(parent)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise HealthMarkerError(
            f"cannot inspect health marker directory: {error}"
        ) from error
    if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
        raise HealthMarkerError(
            "health marker directory must be a real directory"
        )
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise HealthMarkerError(
            f"cannot inspect existing health marker: {error}"
        ) from error
    if stat.S_ISDIR(info.st_mode):
        raise HealthMarkerError("health marker path is a directory")
    try:
        os.unlink(path)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise HealthMarkerError(
            f"cannot remove health marker: {error}"
        ) from error
    return True


def _publish_health_marker(
    config: RecoveryConfig,
    boot_id: str,
) -> dict:
    if not boot_id:
        raise HealthMarkerError("kernel boot id is unavailable")
    if _read_boot_id(config) != boot_id:
        raise HealthMarkerError("kernel boot id changed before health publish")
    path = _health_marker_path(config)
    _ensure_health_marker_dir(path)
    try:
        existing = os.lstat(path)
    except FileNotFoundError:
        existing = None
    except OSError as error:
        raise HealthMarkerError(
            f"cannot inspect health marker path: {error}"
        ) from error
    if existing is not None and stat.S_ISDIR(existing.st_mode):
        raise HealthMarkerError("health marker path is a directory")

    temporary = path.with_name(f".health-ok.{os.getpid()}.tmp")
    try:
        temporary_info = os.lstat(temporary)
    except FileNotFoundError:
        temporary_info = None
    except OSError as error:
        raise HealthMarkerError(
            f"cannot inspect temporary health marker: {error}"
        ) from error
    if temporary_info is not None:
        if stat.S_ISDIR(temporary_info.st_mode):
            raise HealthMarkerError("temporary health marker is a directory")
        try:
            os.unlink(temporary)
        except OSError as error:
            raise HealthMarkerError(
                f"cannot remove stale temporary health marker: {error}"
            ) from error

    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = None
    stream = None
    try:
        descriptor = os.open(temporary, flags, 0o644)
        stream = os.fdopen(descriptor, "w", encoding="ascii", newline="\n")
        descriptor = None
        with stream:
            stream.write(f"{HEALTH_MARKER_MAGIC} boot={boot_id}\n")
            stream.flush()
            os.fsync(stream.fileno())
        stream = None
        _replace_file(temporary, path)
    except OSError as error:
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
        elif descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise HealthMarkerError(
            f"cannot publish health marker: {error}"
        ) from error
    return {
        "path": path.as_posix(),
        "boot_id": boot_id,
        "published": True,
    }


def _ssh_listening(proc: Path) -> bool:
    for name in ("tcp", "tcp6"):
        for line in read_text(proc / "net" / name).splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4:
                continue
            local, state = fields[1], fields[3].upper()
            if state != "0A" or ":" not in local:
                continue
            try:
                port = int(local.rsplit(":", 1)[1], 16)
            except ValueError:
                continue
            if port == 22:
                return True
    return False


def inspect_management(config: RecoveryConfig) -> dict:
    net = rooted(config.sysroot, "/sys/class/net/usb0")
    carrier = read_trimmed(net / "carrier")
    operstate = read_trimmed(net / "operstate").lower()
    usb_ready = carrier == "1" and operstate in ("up", "unknown")
    ssh_listening = _ssh_listening(rooted(config.sysroot, "/proc"))
    return {
        "ready": usb_ready and ssh_listening,
        "usb_ncm": "usb0",
        "usb_carrier": carrier,
        "usb_operstate": operstate,
        "usb_ready": usb_ready,
        "ssh_listening": ssh_listening,
        "ssh_port": 22,
    }


def classify_kernel_line(line: str) -> tuple[str, ...]:
    """Return display-fault categories present in one kernel log record."""
    lowered = line.strip().casefold()
    if (
        "kernel command line:" in lowered
        or "unknown kernel command line parameters" in lowered
        or "cpcmdline=" in lowered
        or lowered.startswith("hardlockup_panic=")
        or lowered.startswith("softlockup_panic=")
    ):
        return ()
    categories = []
    if re.search(r"\birq\s*54\b", lowered):
        categories.append("irq54")
    if "dphy" in lowered and any(
        marker in lowered
        for marker in (
            "error",
            "fail",
            "timeout",
            "can not",
            "not lock",
            "unable",
            "unbalanced",
        )
    ):
        categories.append("dphy")
    if re.search(r"\bte\b", lowered) and any(
        marker in lowered for marker in ("timeout", "fail", "error")
    ):
        categories.append("te")
    if (
        "esd" in lowered
        and "esd_enable parse failed" not in lowered
        and ESD_RECOVERY_END_MARKER not in lowered
        and any(
            marker in lowered
            for marker in (
                "timeout",
                "fail",
                "error",
                "recovery",
                "detect",
                "trigger",
            )
        )
    ):
        categories.append("esd")
    if "underflow" in lowered:
        categories.append("underflow")
    if re.search(r"\bhard[\s_-]?lockup\b", lowered):
        categories.append("hard_lockup")
    if (
        "dsi" in lowered
        and "fifo" in lowered
        and any(
            marker in lowered
            for marker in ("not empty", "timeout", "error", "fail")
        )
    ):
        categories.append("dsi_fifo")
    return tuple(categories)


def parse_kernel_record(line: str) -> tuple[Optional[float], str]:
    """Parse a dmesg line or raw /dev/kmsg record into timestamp and message."""
    stripped = line.strip()
    match = KMSG_RECORD.match(stripped)
    if match is not None:
        return int(match.group(3)) / 1_000_000.0, match.group(4)
    match = DMESG_TIME.match(stripped)
    if match is not None:
        try:
            return float(match.group(1)), match.group(2)
        except ValueError:
            return None, stripped
    return None, stripped


def _read_kernel_log(config: RecoveryConfig) -> tuple[Optional[str], str]:
    path = rooted(config.sysroot, "/dev/kmsg")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        return None, f"cannot open {path}: {error.strerror or error}"
    chunks = []
    total = 0
    records = 0
    try:
        while total < KERNEL_LOG_MAX_BYTES and records < KERNEL_LOG_MAX_RECORDS:
            try:
                chunk = os.read(
                    descriptor,
                    min(65536, KERNEL_LOG_MAX_BYTES - total),
                )
            except BlockingIOError:
                break
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                return None, f"cannot read {path}: {error.strerror or error}"
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            records += 1
    finally:
        os.close(descriptor)
    return b"".join(chunks).decode("utf-8", "replace"), ""


def _read_uptime(config: RecoveryConfig) -> Optional[float]:
    fields = read_trimmed(rooted(config.sysroot, "/proc/uptime"), 256).split()
    if not fields:
        return None
    try:
        value = float(fields[0])
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def inspect_kernel_log(config: RecoveryConfig) -> dict:
    """Fail closed when recent display-fault records are present or unreadable."""
    window = config.log_window_seconds
    source = rooted(config.sysroot, "/dev/kmsg")
    uptime = _read_uptime(config)
    text, error = _read_kernel_log(config)
    if text is None:
        return {
            "ok": False,
            "available": False,
            "source": source.as_posix(),
            "window_seconds": window,
            "uptime": uptime,
            "recent_count": 0,
            "recent": [],
            "detail": error,
        }

    threshold = None if uptime is None else uptime - window
    recent = []
    for raw_line in text.splitlines():
        timestamp, message = parse_kernel_record(raw_line)
        if (ESD_RECOVERY_END_MARKER in message.casefold()
                and timestamp is not None):
            recent = [
                entry for entry in recent
                if not (
                    entry["timestamp"] is not None
                    and entry["timestamp"] <= timestamp
                    and set(entry["categories"]).issubset(
                        TRANSIENT_DISPLAY_FAULT_CATEGORIES
                    )
                )
            ]
            continue
        categories = classify_kernel_line(message)
        if not categories:
            continue
        is_recent = (
            timestamp is None
            or threshold is None
            or timestamp >= threshold
        )
        if not is_recent:
            continue
        entry = {
            "timestamp": timestamp,
            "age_seconds": (
                None
                if timestamp is None or uptime is None
                else round(max(0.0, uptime - timestamp), 3)
            ),
            "categories": list(categories),
            "message": message[:240],
        }
        recent.append(entry)
    if len(recent) > 20:
        recent = recent[-20:]
    recent_count = len(recent)
    return {
        "ok": recent_count == 0,
        "available": True,
        "source": source.as_posix(),
        "window_seconds": window,
        "uptime": uptime,
        "recent_count": recent_count,
        "recent": recent,
        "detail": "",
    }


@dataclass(frozen=True)
class ConnectorState:
    name: str
    path: Path
    card: str
    card_node: Path
    connector_id: Optional[int]
    status: str
    modes: tuple[str, ...]
    enabled: str
    dpms: str

    def ready(self, expected_mode: str) -> bool:
        return (
            self.connector_id is not None
            and self.status == "connected"
            and expected_mode in self.modes
        )

    def healthy(self, expected_mode: str) -> bool:
        return (
            self.ready(expected_mode)
            and self.enabled == "enabled"
            and self.dpms.casefold() == "on"
        )

    def as_dict(self, expected_mode: str) -> dict:
        return {
            "name": self.name,
            "card": self.card,
            "connector_id": self.connector_id,
            "status": self.status,
            "modes": list(self.modes),
            "expected_mode": expected_mode,
            "mode_present": expected_mode in self.modes,
            "enabled": self.enabled,
            "dpms": self.dpms,
            "connected_with_mode": self.ready(expected_mode),
            "healthy": self.healthy(expected_mode),
        }


def read_connectors(config: RecoveryConfig) -> list[ConnectorState]:
    drm = rooted(config.sysroot, "/sys/class/drm")
    result = []
    try:
        candidates = sorted(drm.glob("card*-DSI-*"))
    except OSError:
        return result
    for path in candidates:
        match = DSI_NAME.fullmatch(path.name)
        if not match:
            continue
        card = match.group(1)
        card_node = rooted(config.sysroot, f"/dev/dri/{card}")
        if not card_node.exists():
            continue
        connector_id = None
        raw_id = read_trimmed(path / "connector_id")
        if raw_id.isdigit():
            parsed = int(raw_id)
            if 0 < parsed < 2**32:
                connector_id = parsed
        modes = tuple(
            line.strip()
            for line in read_text(path / "modes").splitlines()
            if line.strip()
        )
        result.append(
            ConnectorState(
                name=path.name,
                path=path,
                card=card,
                card_node=card_node,
                connector_id=connector_id,
                status=read_trimmed(path / "status"),
                modes=modes,
                enabled=read_trimmed(path / "enabled"),
                dpms=read_trimmed(path / "dpms"),
            )
        )
    return result


def query_drm_direct(
    card_node: str | Path,
    connector_id: int,
    library_path: Optional[str] = None,
) -> None:
    """Issue one bounded-by-parent GETCONNECTOR ioctl and free its result."""
    path = Path(card_node)
    if not CARD_NAME.fullmatch(path.name):
        raise RecoveryError("invalid DRM card node")
    card_path = path.as_posix()
    if not 0 < int(connector_id) < 2**32:
        raise RecoveryError("invalid DRM connector id")

    candidates = (library_path,) if library_path else LIBDRM_CANDIDATES
    library = None
    load_errors = []
    for candidate in candidates:
        if candidate is None:
            continue
        try:
            library = ctypes.CDLL(str(candidate), use_errno=True)
            break
        except OSError as error:
            load_errors.append(str(error))
    if library is None:
        raise OSError(errno.ENOENT, "libdrm unavailable: " + "; ".join(load_errors))

    get_connector = library.drmModeGetConnector
    get_connector.argtypes = [ctypes.c_int, ctypes.c_uint32]
    get_connector.restype = ctypes.c_void_p
    free_connector = library.drmModeFreeConnector
    free_connector.argtypes = [ctypes.c_void_p]
    free_connector.restype = None

    flags = getattr(os, "O_RDWR", 2) | getattr(os, "O_CLOEXEC", 0)
    fd = None
    try:
        fd = os.open(card_path, flags)
        ctypes.set_errno(0)
        result = get_connector(fd, int(connector_id))
        if not result:
            failure = ctypes.get_errno()
            raise OSError(failure or errno.EIO, "drmModeGetConnector failed")
        free_connector(result)
    finally:
        if fd is not None:
            os.close(fd)


def query_drm_via_child(
    card_node: Path,
    connector_id: int,
    *,
    timeout: float,
    script_path: Optional[Path] = None,
    python: Optional[str] = None,
    run: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> tuple[bool, str]:
    script = script_path or Path(__file__).resolve()
    executable = python or sys.executable
    execute = subprocess.run if run is None else run
    argv = [
        executable,
        "-B",
        script.as_posix(),
        "_drm-query",
        card_node.as_posix(),
        str(connector_id),
    ]
    try:
        result = execute(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"GETCONNECTOR timed out after {timeout:g}s"
    except OSError as error:
        return False, str(error)
    if result.returncode == 0:
        return True, "GETCONNECTOR completed"
    detail = " ".join((result.stderr or result.stdout or "probe failed").split())
    return False, detail[:240]


def make_drm_query(config: RecoveryConfig) -> Callable[[Path, int], tuple[bool, str]]:
    def query(card_node: Path, connector_id: int) -> tuple[bool, str]:
        return query_drm_via_child(
            card_node,
            connector_id,
            timeout=config.query_timeout,
        )

    return query


class StateRecorder:
    def __init__(self, config: RecoveryConfig, clock: SystemClock):
        self.config = config
        self.clock = clock
        self.started_monotonic = clock.monotonic()
        self.started_at = datetime.fromtimestamp(
            clock.wall(), tz=timezone.utc
        ).isoformat()
        self.state_dir = Path(config.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass
        self.status_path = self.state_dir / "status.json"
        self.log_path = self.state_dir / "run.log"
        if self.status_path.is_symlink() or self.log_path.is_symlink():
            raise RecoveryError("runtime state paths must not be symlinks")
        self.payload = {
            "schema": 1,
            "marker": RUNTIME_MARKER,
            "pid": os.getpid(),
            "boot_id": _read_boot_id(config),
            "started_at": self.started_at,
            "ended_at": None,
            "elapsed_ms": 0,
            "phase": "starting",
            "outcome": "running",
            "reason": None,
            "detail": None,
            "reboot_requested": False,
            "ssh_retained": None,
            "management": None,
            "modules": [],
            "display": None,
            "display_gate": None,
            "kernel_log": None,
            "touch": None,
            "graphics": {},
            "stop": None,
            "health": None,
            "health_marker": None,
        }
        self.log_path.write_text("", encoding="utf-8")
        self._write()
        self.event("run_started")

    def _write(self) -> None:
        self.payload["elapsed_ms"] = int(
            round(
                (self.clock.monotonic() - self.started_monotonic) * 1000
            )
        )
        temporary = self.status_path.with_name(".status.json.tmp")
        data = json.dumps(
            self.payload, ensure_ascii=False, indent=2, sort_keys=True
        ) + "\n"
        temporary.write_text(data, encoding="utf-8")
        _replace_file(temporary, self.status_path)

    def update(self, phase: Optional[str] = None, **values: object) -> None:
        if phase is not None:
            self.payload["phase"] = phase
        self.payload.update(values)
        self._write()

    def event(self, name: str, **fields: object) -> None:
        record = {
            "t": round(self.clock.monotonic(), 3),
            "event": name,
            **fields,
        }
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        try:
            with self.log_path.open("a", encoding="utf-8") as stream:
                stream.write(line)
        except OSError:
            pass

    def finish(
        self,
        outcome: str,
        reason: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> dict:
        self.payload["phase"] = "finished"
        self.payload["outcome"] = outcome
        self.payload["reason"] = reason
        self.payload["detail"] = detail
        self.payload["ended_at"] = datetime.fromtimestamp(
            self.clock.wall(), tz=timezone.utc
        ).isoformat()
        self._write()
        self.event("run_finished", outcome=outcome, reason=reason)
        return self.payload


class ConnectorProbe:
    def __init__(
        self,
        config: RecoveryConfig,
        clock: SystemClock,
        query: Callable[[Path, int], tuple[bool, str]],
        recorder: StateRecorder,
    ):
        self.config = config
        self.clock = clock
        self.query = query
        self.recorder = recorder
        self.next_query: dict[Path, float] = {}
        self.query_count = 0
        self.query_errors: list[str] = []

    def _run_query(self, connector: ConnectorState) -> bool:
        if connector.connector_id is None:
            self.query_errors.append(f"{connector.name}: missing connector id")
            return False
        self.query_count += 1
        self.recorder.event(
            "connector_query",
            connector=connector.name,
            connector_id=connector.connector_id,
        )
        try:
            ok, detail = self.query(connector.card_node, connector.connector_id)
        except Exception as error:
            ok, detail = False, str(error)
        if not ok:
            self.query_errors.append(f"{connector.name}: {detail}")
            self.recorder.event(
                "connector_query_failed",
                connector=connector.name,
                detail=detail,
            )
        return bool(ok)

    def read(self) -> list[ConnectorState]:
        connectors = read_connectors(self.config)
        now = self.clock.monotonic()
        queried = False
        for connector in connectors:
            needs_query = (
                connector.status in ("", "unknown") or not connector.modes
            )
            due = self.next_query.get(connector.path, 0.0) <= now
            if needs_query and due:
                self.next_query[connector.path] = now + self.config.query_retry
                self._run_query(connector)
                queried = True
        if queried:
            connectors = read_connectors(self.config)
        return connectors

    def summary(self) -> dict:
        return {"count": self.query_count, "errors": self.query_errors[-5:]}


def _choose_connector(
    connectors: Sequence[ConnectorState], expected_mode: str
) -> Optional[ConnectorState]:
    for predicate in (
        lambda item: item.healthy(expected_mode),
        lambda item: item.ready(expected_mode),
        lambda item: item.status == "connected",
    ):
        for connector in connectors:
            if predicate(connector):
                return connector
    return connectors[0] if connectors else None


def _scan_processes(config: RecoveryConfig) -> dict[str, list[int]]:
    result: dict[str, list[int]] = {}
    proc = rooted(config.sysroot, "/proc")
    try:
        entries = list(proc.iterdir())
    except OSError:
        return result
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid <= 1:
            continue
        name = read_trimmed(entry / "comm", 256)
        if name:
            result.setdefault(name, []).append(pid)
    for pids in result.values():
        pids.sort()
    return result


def _fd_target(path: Path) -> Optional[str]:
    try:
        return os.readlink(path)
    except OSError:
        target = read_trimmed(path, 1024)
        return target or None


def inspect_touch(
    config: RecoveryConfig,
    processes: Optional[Mapping[str, Sequence[int]]] = None,
) -> dict:
    input_root = rooted(config.sysroot, "/sys/class/input")
    events: list[str] = []
    names: list[str] = []
    try:
        candidates = sorted(input_root.glob("event*"))
    except OSError:
        candidates = []
    for event_dir in candidates:
        if not re.fullmatch(r"event[0-9]+", event_dir.name, re.ASCII):
            continue
        name = read_trimmed(event_dir / "device" / "name", 256)
        if name == TOUCH_NAME:
            events.append(event_dir.name)
            names.append(name)
    process_map = _scan_processes(config) if processes is None else processes
    expected_names = set(events)
    valid_targets = {f"/dev/input/{event}" for event in expected_names}
    cage_pids = list(process_map.get("cage", ()))
    cage_owns_fd = False
    if expected_names:
        for pid in cage_pids:
            if pid <= 1:
                continue
            fd_dir = rooted(config.sysroot, f"/proc/{pid}/fd")
            try:
                descriptors = list(fd_dir.iterdir())
            except OSError:
                continue
            for descriptor in descriptors:
                target = _fd_target(descriptor)
                if target in valid_targets:
                    cage_owns_fd = True
                    break
            if cage_owns_fd:
                break
    return {
        "present": bool(events),
        "device_name": TOUCH_NAME,
        "events": events,
        "matches": names,
        "cage_owns_fd": cage_owns_fd,
        "cage_pids": cage_pids,
    }


def inspect_graphics(config: RecoveryConfig) -> dict:
    processes = _scan_processes(config)
    return {
        "processes": processes,
        "cage_running": bool(processes.get("cage")),
        "cog_running": bool(processes.get("cog")),
    }


def inspect_display_gate(
    config: RecoveryConfig,
    probe: ConnectorProbe,
    *,
    launch_only: bool = False,
) -> tuple[dict, Optional[ConnectorState]]:
    """Evaluate management, connector and recent-kernel-log hard gates."""
    management = inspect_management(config)
    connectors = probe.read()
    connector = _choose_connector(connectors, config.expected_mode)
    display_ok = bool(
        connector
        and (
            connector.ready(config.expected_mode)
            if launch_only
            else connector.healthy(config.expected_mode)
        )
    )
    kernel_log = inspect_kernel_log(config)
    reasons = []
    if not management["ready"]:
        reasons.append("management")
    if not display_ok:
        reasons.append("connector")
    if not kernel_log["ok"]:
        reasons.append("kernel_log")
    snapshot = {
        "ready": not reasons,
        "mode": "launch" if launch_only else "health",
        "reasons": reasons,
        "management": management,
        "connectors": [
            item.as_dict(config.expected_mode) for item in connectors
        ],
        "display": (
            connector.as_dict(config.expected_mode)
            if connector is not None
            else None
        ),
        "display_ok": display_ok,
        "kernel_log": kernel_log,
        "log_ok": kernel_log["ok"],
    }
    return snapshot, connector


def inspect_health(
    config: RecoveryConfig,
    probe: ConnectorProbe,
    service: str,
) -> dict:
    display_gate, _ = inspect_display_gate(config, probe)
    management = display_gate["management"]
    processes = _scan_processes(config)
    touch = inspect_touch(config, processes)
    cage_running = bool(processes.get("cage"))
    cog_running = bool(processes.get("cog"))
    display_ok = display_gate["display_ok"]
    log_ok = display_gate["log_ok"]
    touch_ok = touch["present"] and touch["cage_owns_fd"]
    graphics_ok = cage_running and cog_running
    healthy = bool(
        management["ready"]
        and display_ok
        and log_ok
        and touch_ok
        and graphics_ok
    )
    return {
        "healthy": healthy,
        "management": management,
        "display": display_gate["display"],
        "display_ok": display_ok,
        "kernel_log": display_gate["kernel_log"],
        "log_ok": log_ok,
        "display_gate": display_gate,
        "touch": touch,
        "touch_ok": touch_ok,
        "graphics": {
            "service": service,
            "cage_running": cage_running,
            "cog_running": cog_running,
            "cage_pids": processes.get("cage", []),
            "cog_pids": processes.get("cog", []),
        },
        "graphics_ok": graphics_ok,
        "query": probe.summary(),
    }


def _module_loaded(config: RecoveryConfig, module: str) -> bool:
    for line in read_text(rooted(config.sysroot, "/proc/modules")).splitlines():
        fields = line.split()
        if fields and fields[0] == module:
            return True
    return False


def ensure_modules(
    config: RecoveryConfig,
    runner: CommandRunner,
    clock: SystemClock,
    overall_deadline: float,
    recorder: StateRecorder,
) -> tuple[bool, list[dict], str]:
    results = []
    for module in MODULES:
        if _module_loaded(config, module):
            entry = {"module": module, "action": "already_loaded", "ok": True}
            results.append(entry)
            recorder.event("module_loaded", module=module)
            continue
        remaining = overall_deadline - clock.monotonic()
        timeout = min(config.module_timeout, max(0.0, remaining))
        result = runner.run(["modprobe", module], timeout=timeout)
        ok = result.returncode == 0 and not result.timed_out
        entry = {
            "module": module,
            "action": "modprobe",
            "ok": ok,
            "returncode": result.returncode,
            "timed_out": result.timed_out,
            "stderr": result.stderr,
        }
        results.append(entry)
        recorder.event(
            "module_result",
            module=module,
            ok=ok,
            returncode=result.returncode,
            timed_out=result.timed_out,
        )
        if not ok:
            return False, results, f"modprobe {module} failed"
    return True, results, ""


def _wait_management(
    config: RecoveryConfig,
    clock: SystemClock,
    deadline: float,
) -> Optional[dict]:
    while True:
        snapshot = inspect_management(config)
        if snapshot["ready"]:
            return snapshot
        now = clock.monotonic()
        if now >= deadline:
            return None
        clock.sleep(min(config.poll_interval, deadline - now))


def _wait_display_gate(
    config: RecoveryConfig,
    clock: SystemClock,
    probe: ConnectorProbe,
    deadline: float,
    recorder: StateRecorder,
    *,
    launch_only: bool = False,
) -> dict:
    last_signature = None
    while True:
        snapshot, _ = inspect_display_gate(
            config,
            probe,
            launch_only=launch_only,
        )
        recent = snapshot["kernel_log"]["recent"]
        signature = tuple(
            (
                snapshot["management"]["ready"],
                snapshot["display_ok"],
                snapshot["log_ok"],
                snapshot["kernel_log"]["available"],
                snapshot["kernel_log"]["recent_count"],
                tuple(
                    (
                        item["name"],
                        item["connector_id"],
                        item["status"],
                        tuple(item["modes"]),
                        item["enabled"],
                        item["dpms"],
                    )
                    for item in snapshot["connectors"]
                ),
                tuple(
                    (
                        entry["categories"],
                        entry["message"],
                    )
                    for entry in recent[-3:]
                ),
            )
        )
        if signature != last_signature:
            recorder.event(
                "display_gate_state",
                ready=snapshot["ready"],
                reasons=snapshot["reasons"],
                connectors=snapshot["connectors"],
                kernel_log=snapshot["kernel_log"],
            )
            last_signature = signature
        if snapshot["ready"]:
            return snapshot
        now = clock.monotonic()
        if now >= deadline:
            return snapshot
        clock.sleep(min(config.poll_interval, deadline - now))


def _display_gate_detail(snapshot: Mapping[str, object]) -> str:
    reasons = list(snapshot.get("reasons", ()))
    details = []
    if "management" in reasons:
        details.append("USB NCM/SSH unavailable")
    if "connector" in reasons:
        mode = snapshot.get("mode")
        if mode == "launch":
            details.append(
                "DSI connector lacks connected/720x1612 mode"
            )
        else:
            details.append(
                "DSI connector lacks connected/720x1612/enabled/dpms On"
            )
    if "kernel_log" in reasons:
        kernel_log = snapshot.get("kernel_log") or {}
        recent = kernel_log.get("recent") or []
        categories = sorted(
            {
                category
                for entry in recent
                for category in entry.get("categories", ())
            }
        )
        if not kernel_log.get("available", False):
            details.append("kernel log is unavailable")
        elif categories:
            details.append(
                "recent kernel display faults: " + ",".join(categories)
            )
        else:
            details.append("recent kernel display faults")
    return "; ".join(details) if details else "display hard gate blocked"


def _available_graphics_service(config: RecoveryConfig) -> Optional[str]:
    init_dir = rooted(config.sysroot, "/etc/init.d")
    override = config.graphics_service_override
    if override is not None:
        path = init_dir / override
        if override in GRAPHICS_SERVICES and path.is_file():
            return override
        return None
    for name in GRAPHICS_SERVICES:
        if (init_dir / name).is_file():
            return name
    return None


def choose_graphics_service(
    config: RecoveryConfig,
    recorder: StateRecorder,
) -> Optional[str]:
    override = config.graphics_service_override
    selected = _available_graphics_service(config)
    if override is not None and selected is None:
        recorder.event(
            "graphics_override_unavailable",
            service=override,
        )
    return selected


def _service_command(
    config: RecoveryConfig,
    service: str,
    action: str,
    runner: CommandRunner,
    timeout: float,
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    script = rooted(config.sysroot, f"/etc/init.d/{service}")
    if not script.is_file():
        return {
            "service": service,
            "action": action,
            "attempted": False,
            "ok": True,
            "detail": "init script absent",
        }
    timeout = max(0.001, timeout)
    result = runner.run([str(script), action], timeout=timeout, env=env)
    return {
        "service": service,
        "action": action,
        "attempted": True,
        "ok": result.returncode == 0 and not result.timed_out,
        "returncode": result.returncode,
        "timed_out": result.timed_out,
        "timeout": timeout,
        "stderr": result.stderr,
    }


def _signal_remaining_graphics(
    config: RecoveryConfig,
    clock: SystemClock,
    signal_process: Optional[Callable[[int, int], None]],
) -> dict:
    graphics = inspect_graphics(config)
    remaining = {
        name: list(graphics["processes"].get(name, ()))
        for name in GRAPHICS_PROCESS_NAMES
        if graphics["processes"].get(name)
    }
    if not remaining:
        return {"signaled": [], "remaining": []}
    if signal_process is None:
        if Path(config.sysroot).resolve() != Path("/").resolve():
            return {
                "signaled": [],
                "remaining": [
                    {"name": name, "pid": pid}
                    for name, pids in sorted(remaining.items())
                    for pid in pids
                ],
                "fallback_skipped": "offline sysroot",
            }
        signal_process = os.kill

    signaled = []
    for name, pids in sorted(remaining.items()):
        for pid in pids:
            if pid <= 1:
                continue
            try:
                signal_process(pid, signal.SIGTERM)
                signaled.append({"name": name, "pid": pid, "signal": "TERM"})
            except OSError:
                pass
    deadline = clock.monotonic() + min(
        MAX_PROCESS_FALLBACK_SECONDS, config.service_timeout
    )
    while clock.monotonic() < deadline:
        after = inspect_graphics(config)
        if not after["cage_running"] and not after["cog_running"]:
            break
        clock.sleep(min(0.2, max(0.0, deadline - clock.monotonic())))
    after = inspect_graphics(config)
    sigkill = getattr(signal, "SIGKILL", None)
    kill_signal = sigkill if sigkill is not None else signal.SIGTERM
    for name in sorted(GRAPHICS_PROCESS_NAMES):
        for pid in after["processes"].get(name, []):
            if pid <= 1:
                continue
            try:
                signal_process(pid, kill_signal)
                signaled.append({
                    "name": name,
                    "pid": pid,
                    "signal": "KILL" if sigkill is not None else "TERM",
                })
            except OSError:
                pass
    final = inspect_graphics(config)
    return {
        "signaled": signaled,
        "remaining": [
            {"name": name, "pid": pid}
            for name in sorted(GRAPHICS_PROCESS_NAMES)
            for pid in final["processes"].get(name, [])
        ],
    }


def stop_graphics(
    config: RecoveryConfig,
    selected: Optional[str],
    runner: CommandRunner,
    clock: SystemClock,
    recorder: StateRecorder,
    signal_process: Optional[Callable[[int, int], None]] = None,
) -> dict:
    services = []
    for name in (
        selected,
        *LEGACY_GRAPHICS_SERVICES,
        *GRAPHICS_SERVICES,
    ):
        if name and name not in services:
            services.append(name)
    existing = [
        service
        for service in services
        if rooted(config.sysroot, f"/etc/init.d/{service}").is_file()
    ]
    per_service_timeout = (
        config.service_timeout / len(existing)
        if existing
        else 0.0
    )
    commands = []
    for service in existing:
        result = _service_command(
            config,
            service,
            "stop",
            runner,
            per_service_timeout,
        )
        if result["attempted"]:
            commands.append(result)
            recorder.event(
                "graphics_stop",
                service=service,
                ok=result["ok"],
                returncode=result.get("returncode"),
            )
    process_fallback = _signal_remaining_graphics(
        config, clock, signal_process
    )
    result = {
        "attempted": bool(commands),
        "commands": commands,
        "process_fallback": process_fallback,
        "all_commands_ok": all(item["ok"] for item in commands),
        "service_timeout_budget": config.service_timeout,
        "process_fallback_budget": min(
            MAX_PROCESS_FALLBACK_SECONDS, config.service_timeout
        ),
    }
    recorder.event("graphics_stopped", result=result)
    return result


def _wait_health(
    config: RecoveryConfig,
    clock: SystemClock,
    probe: ConnectorProbe,
    service: str,
    deadline: float,
    on_late_touch=None,
) -> tuple[bool, dict, int]:
    consecutive = 0
    snapshot: dict = {}
    while True:
        snapshot = inspect_health(config, probe, service)
        if on_late_touch is not None and not snapshot["healthy"]:
            touch = snapshot.get("touch") or {}
            graphics = snapshot.get("graphics") or {}
            if (
                touch.get("present")
                and not touch.get("cage_owns_fd")
                and graphics.get("cage_running")
            ):
                on_late_touch(snapshot)
                snapshot = inspect_health(config, probe, service)
        if snapshot["healthy"]:
            consecutive += 1
            if consecutive >= config.health_confirmations:
                return True, snapshot, consecutive
        else:
            consecutive = 0
        now = clock.monotonic()
        if now >= deadline:
            return False, snapshot, consecutive
        clock.sleep(min(config.poll_interval, deadline - now))


def _acquire_lock(state_dir: Path) -> Path | int:
    lock = state_dir / "run.lock"
    if _fcntl is None:
        try:
            lock.mkdir(mode=0o700)
        except FileExistsError as error:
            raise BlockingIOError("screen recovery is already running") from error
        return lock

    if lock.is_dir():
        raise BlockingIOError("screen recovery is already running")
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(lock.as_posix(), flags, 0o600)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.ELOOP):
            raise BlockingIOError(
                "screen recovery lock is unavailable"
            ) from error
        raise
    try:
        _fcntl.flock(descriptor, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except OSError as error:
        os.close(descriptor)
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            raise BlockingIOError("screen recovery is already running") from error
        raise
    try:
        os.ftruncate(descriptor, 0)
        os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
    except OSError:
        pass
    return descriptor


def _release_lock(state_dir: Path, lock: Path | int) -> None:
    if isinstance(lock, int):
        os.close(lock)
        return
    try:
        lock.rmdir()
    except OSError:
        pass


def run_recovery(
    config: Optional[RecoveryConfig] = None,
    *,
    runner: Optional[CommandRunner] = None,
    clock: Optional[SystemClock] = None,
    query: Optional[Callable[[Path, int], tuple[bool, str]]] = None,
    signal_process: Optional[Callable[[int, int], None]] = None,
) -> dict:
    config = config or RecoveryConfig.from_environment()
    runner = runner or CommandRunner()
    clock = clock or SystemClock()
    query = query or make_drm_query(config)

    state_dir = Path(config.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        lock = _acquire_lock(state_dir)
    except BlockingIOError:
        return {
            "outcome": "busy",
            "reason": "already_running",
            "reboot_requested": False,
        }

    recorder = None
    overall_deadline = clock.monotonic() + config.total_timeout
    graphics_attempted = False
    selected_service: Optional[str] = None
    stop_result = None
    succeeded = False
    try:
        # Clear any earlier lease only after winning the single-instance lock
        # and before constructing state files. A busy peer keeps its lease.
        try:
            marker_removed = _clear_health_marker(config)
            marker_clear_error = None
        except HealthMarkerError as error:
            marker_removed = False
            marker_clear_error = str(error)
        recorder = StateRecorder(config, clock)
        boot_id = _read_boot_id(config)
        if marker_clear_error is not None:
            recorder.event("health_marker_clear_failed", detail=marker_clear_error)
            recorder.update(
                "preflight",
                health_marker={
                    "path": _health_marker_path(config).as_posix(),
                    "boot_id": boot_id or None,
                    "published": False,
                    "detail": marker_clear_error,
                },
            )
            return recorder.finish(
                "failed",
                "health_marker_failed",
                marker_clear_error,
            )
        if not boot_id:
            recorder.update(
                "preflight",
                health_marker={
                    "path": _health_marker_path(config).as_posix(),
                    "boot_id": None,
                    "published": False,
                    "detail": "kernel boot id unavailable",
                },
            )
            recorder.event(
                "boot_id_unavailable",
                path=rooted(config.sysroot, BOOT_ID_PATH).as_posix(),
            )
            result = recorder.finish(
                "failed",
                "boot_id_unavailable",
                "kernel boot id is unavailable or invalid",
            )
            return result

        recorder.update(
            "preflight",
            health_marker={
                "path": _health_marker_path(config).as_posix(),
                "boot_id": boot_id,
                "published": False,
                "cleared_existing": marker_removed,
            },
        )

        # Repeated invocation on an already healthy boot is a no-op.  A fresh
        # live health read is required before republishing the trial lease.
        current_service = _available_graphics_service(config)
        preflight_probe = None
        if (
            current_service is not None
            and inspect_management(config)["ready"]
            and any(
                connector.healthy(config.expected_mode)
                for connector in read_connectors(config)
            )
        ):
            preflight_probe = ConnectorProbe(config, clock, query, recorder)
            current_health = inspect_health(
                config, preflight_probe, current_service
            )
            if current_health["healthy"]:
                try:
                    marker = _publish_health_marker(config, boot_id)
                except HealthMarkerError as error:
                    recorder.event(
                        "health_marker_publish_failed",
                        detail=str(error),
                    )
                    stop_result = stop_graphics(
                        config,
                        current_service,
                        runner,
                        clock,
                        recorder,
                        signal_process,
                    )
                    retained = inspect_management(config)
                    recorder.update(
                        health=current_health,
                        stop=stop_result,
                        ssh_retained=retained["ready"],
                        health_marker={
                            "path": _health_marker_path(config).as_posix(),
                            "boot_id": boot_id,
                            "published": False,
                            "detail": str(error),
                        },
                    )
                    result = recorder.finish(
                        "failed",
                        "health_marker_failed",
                        str(error),
                    )
                    return result
                retained = inspect_management(config)
                recorder.update(
                    "already_healthy",
                    health=current_health,
                    display=current_health.get("display"),
                    kernel_log=current_health.get("kernel_log"),
                    touch=current_health.get("touch"),
                    graphics=current_health.get("graphics"),
                    query=preflight_probe.summary(),
                    ssh_retained=retained["ready"],
                    health_marker=marker,
                )
                recorder.event("already_healthy", health=current_health)
                result = recorder.finish("success")
                succeeded = True
                return result

        probe = preflight_probe or ConnectorProbe(config, clock, query, recorder)
        recorder.update("management_wait")
        management_deadline = min(
            overall_deadline,
            clock.monotonic() + config.management_timeout,
        )
        management = _wait_management(config, clock, management_deadline)
        if management is None:
            failed_management = inspect_management(config)
            recorder.update(management=failed_management, ssh_retained=False)
            recorder.event("management_timeout", state=failed_management)
            return recorder.finish(
                "failed",
                "management_unavailable",
                "USB NCM/SSH did not become ready before the timeout",
            )
        recorder.update(management=management, ssh_retained=True)
        recorder.event("management_ready", state=management)

        recorder.update("module_prepare")
        modules_ok, modules, module_error = ensure_modules(
            config,
            runner,
            clock,
            overall_deadline,
            recorder,
        )
        recorder.update(modules=modules)
        if not modules_ok:
            retained = inspect_management(config)
            recorder.update(ssh_retained=retained["ready"])
            return recorder.finish(
                "failed",
                "display_module_failure",
                module_error,
            )

        recorder.update("display_wait")
        display_deadline = min(
            overall_deadline,
            clock.monotonic() + config.display_timeout,
        )
        display_gate = _wait_display_gate(
            config,
            clock,
            probe,
            display_deadline,
            recorder,
            launch_only=True,
        )
        recorder.update(
            display=display_gate["display"],
            display_gate=display_gate,
            kernel_log=display_gate["kernel_log"],
            query=probe.summary(),
        )
        if not display_gate["ready"]:
            retained = inspect_management(config)
            recorder.update(
                ssh_retained=retained["ready"],
                management=retained,
            )
            recorder.event(
                "display_gate_blocked",
                gate=display_gate,
                query=probe.summary(),
            )
            return recorder.finish(
                "failed",
                "display_unavailable",
                _display_gate_detail(display_gate),
            )

        recorder.update("graphics_select")
        selected_service = choose_graphics_service(config, recorder)
        if selected_service is None:
            retained = inspect_management(config)
            recorder.update(ssh_retained=retained["ready"])
            return recorder.finish(
                "failed",
                "graphics_service_missing",
                "no supported graphics init script is installed",
            )

        for legacy in LEGACY_GRAPHICS_SERVICES:
            legacy_timeout = min(
                config.service_timeout,
                max(0.001, overall_deadline - clock.monotonic()),
            )
            legacy_result = _service_command(
                config,
                legacy,
                "stop",
                runner,
                legacy_timeout,
            )
            if legacy_result["attempted"]:
                recorder.event(
                    "legacy_graphics_stop",
                    service=legacy,
                    ok=legacy_result["ok"],
                )

        pre_start_gate, _ = inspect_display_gate(
            config,
            probe,
            launch_only=True,
        )
        recorder.update(
            display=pre_start_gate["display"],
            display_gate=pre_start_gate,
            kernel_log=pre_start_gate["kernel_log"],
            query=probe.summary(),
        )
        if not pre_start_gate["ready"]:
            retained = inspect_management(config)
            recorder.update(
                ssh_retained=retained["ready"],
                management=retained,
            )
            recorder.event(
                "display_gate_blocked_before_start",
                gate=pre_start_gate,
                query=probe.summary(),
            )
            return recorder.finish(
                "failed",
                "display_unavailable",
                _display_gate_detail(pre_start_gate),
            )

        touch_before = inspect_touch(config)
        touch_was_absent = not touch_before["present"]
        env = dict(os.environ)
        if not touch_before["present"]:
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
        recorder.update(
            "graphics_start",
            graphics={
                "service": selected_service,
                "start_requested": True,
                "touch_present_before_start": touch_before["present"],
            },
        )
        remaining = overall_deadline - clock.monotonic()
        graphics_attempted = True
        start_result = _service_command(
            config,
            selected_service,
            "start",
            runner,
            min(config.service_timeout, max(0.01, remaining)),
            env=env,
        )
        recorder.event(
            "graphics_start",
            service=selected_service,
            ok=start_result["ok"],
            returncode=start_result.get("returncode"),
            timed_out=start_result.get("timed_out", False),
        )
        if not start_result["ok"]:
            stop_result = stop_graphics(
                config,
                selected_service,
                runner,
                clock,
                recorder,
                signal_process,
            )
            retained = inspect_management(config)
            recorder.update(
                graphics={
                    "service": selected_service,
                    "start_requested": True,
                    "start_ok": False,
                    "start_result": start_result,
                },
                stop=stop_result,
                ssh_retained=retained["ready"],
                health=inspect_health(config, probe, selected_service),
            )
            return recorder.finish(
                "failed",
                "graphics_start_failed",
                start_result.get("stderr") or "graphics service start failed",
            )

        recorder.update("health_wait")
        health_deadline = min(
            overall_deadline,
            clock.monotonic() + config.touch_timeout,
        )
        late_touch_rejoined = False

        def rejoin_late_touch(snapshot: dict) -> None:
            nonlocal late_touch_rejoined
            if late_touch_rejoined or not touch_was_absent:
                return
            late_touch_rejoined = True
            recorder.event(
                "late_touch_rejoin_start",
                service=selected_service,
            )
            stopped = stop_graphics(
                config,
                selected_service,
                runner,
                clock,
                recorder,
                signal_process,
            )
            remaining_restart = overall_deadline - clock.monotonic()
            restarted = _service_command(
                config,
                selected_service,
                "start",
                runner,
                min(config.service_timeout, max(0.01, remaining_restart)),
            )
            recorder.event(
                "late_touch_rejoin",
                service=selected_service,
                ok=restarted["ok"],
                returncode=restarted.get("returncode"),
                timed_out=restarted.get("timed_out", False),
                stop=stopped,
            )

        healthy, health, confirmations = _wait_health(
            config,
            clock,
            probe,
            selected_service,
            health_deadline,
            on_late_touch=rejoin_late_touch if touch_was_absent else None,
        )
        health["confirmations"] = confirmations
        recorder.update(
            health=health,
            display=health.get("display"),
            touch=health.get("touch"),
            query=probe.summary(),
        )
        if not healthy:
            recorder.event("health_timeout", health=health)
            stop_result = stop_graphics(
                config,
                selected_service,
                runner,
                clock,
                recorder,
                signal_process,
            )
            retained = inspect_management(config)
            recorder.update(
                graphics={
                    **health["graphics"],
                    "start_requested": True,
                    "start_ok": True,
                },
                stop=stop_result,
                ssh_retained=retained["ready"],
            )
            missing = []
            if not health["management"]["ready"]:
                missing.append("ssh")
            if not health["display_ok"]:
                missing.append("display")
            if not health["log_ok"]:
                missing.append("kernel_log")
            if not health["touch_ok"]:
                missing.append("touch")
            if not health["graphics_ok"]:
                missing.append("cage/cog")
            return recorder.finish(
                "failed",
                "health_timeout",
                "missing " + ",".join(missing) if missing else "unstable health",
            )

        try:
            marker = _publish_health_marker(config, boot_id)
        except HealthMarkerError as error:
            recorder.event("health_marker_publish_failed", detail=str(error))
            stop_result = stop_graphics(
                config,
                selected_service,
                runner,
                clock,
                recorder,
                signal_process,
            )
            retained = inspect_management(config)
            recorder.update(
                stop=stop_result,
                ssh_retained=retained["ready"],
                health_marker={
                    "path": _health_marker_path(config).as_posix(),
                    "boot_id": boot_id,
                    "published": False,
                    "detail": str(error),
                },
            )
            result = recorder.finish(
                "failed",
                "health_marker_failed",
                str(error),
            )
            return result

        retained = inspect_management(config)
        recorder.update(
            graphics={
                **health["graphics"],
                "start_requested": True,
                "start_ok": True,
            },
            ssh_retained=retained["ready"],
            health_marker=marker,
        )
        recorder.event("health_ready", health=health, health_marker=marker)
        result = recorder.finish("success")
        succeeded = True
        return result
    except Exception as error:
        if graphics_attempted and selected_service is not None:
            try:
                stop_result = stop_graphics(
                    config,
                    selected_service,
                    runner,
                    clock,
                    recorder,
                    signal_process,
                )
            except Exception as stop_error:
                recorder.event("graphics_stop_failed", detail=str(stop_error))
        retained = inspect_management(config)
        if recorder is not None:
            recorder.update(
                stop=stop_result,
                ssh_retained=retained["ready"],
            )
            recorder.event(
                "runtime_error",
                error_type=type(error).__name__,
                detail=str(error),
            )
            return recorder.finish(
                "failed",
                "runtime_error",
                f"{type(error).__name__}: {error}",
            )
        raise
    finally:
        if recorder is not None and not succeeded:
            try:
                _clear_health_marker(config)
            except HealthMarkerError as error:
                recorder.event(
                    "health_marker_clear_failed",
                    detail=str(error),
                )
        _release_lock(state_dir, lock)


def read_status(state_dir: Path) -> Optional[dict]:
    path = Path(state_dir) / "status.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    runner: Optional[CommandRunner] = None,
    clock: Optional[SystemClock] = None,
    query: Optional[Callable[[Path, int], tuple[bool, str]]] = None,
    signal_process: Optional[Callable[[int, int], None]] = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--sysroot", type=Path)
    run_parser.add_argument("--state-dir", type=Path)
    run_parser.add_argument("--attempts", type=int, default=1)
    run_parser.add_argument("--retry-delay", type=float, default=8.0)

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "NX_SCREEN_RECOVERY_STATE_DIR",
                "/run/nx302j-screen-recovery",
            )
        ),
    )

    query_parser = subparsers.add_parser("_drm-query", help=argparse.SUPPRESS)
    query_parser.add_argument("card_node", type=Path)
    query_parser.add_argument("connector_id", type=int)

    args = parser.parse_args(argv)
    if args.command == "status":
        payload = read_status(args.state_dir)
        if payload is None:
            print("screen recovery status is unavailable", file=sys.stderr)
            return 1
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "_drm-query":
        try:
            query_drm_direct(args.card_node, args.connector_id)
        except (AttributeError, OSError, RecoveryError) as error:
            print(f"KMS query failed: {error}", file=sys.stderr)
            return 1
        return 0

    try:
        config = RecoveryConfig.from_environment(
            sysroot=args.sysroot,
            state_dir=args.state_dir,
        )
    except RecoveryError as error:
        print(f"screen recovery configuration error: {error}", file=sys.stderr)
        return 2
    if not 1 <= args.attempts <= 3 or not 0.0 <= args.retry_delay <= 60.0:
        print("screen recovery retry policy is out of bounds", file=sys.stderr)
        return 2
    result = {}
    for attempt in range(args.attempts):
        result = run_recovery(
            config,
            runner=runner,
            clock=clock,
            query=query,
            signal_process=signal_process,
        )
        if result.get("outcome") == "success" or attempt + 1 >= args.attempts:
            break
        if clock is not None:
            clock.sleep(args.retry_delay)
        else:
            time.sleep(args.retry_delay)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("outcome") == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
