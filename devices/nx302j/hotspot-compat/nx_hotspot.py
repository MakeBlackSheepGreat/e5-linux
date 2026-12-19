"""Bridge UFI-TOOLS hotspot requests to the NX302J ucode adapter.

Only the two UFI-TOOLS hotspot field names and the three implemented hotspot
actions are handled here. Actions run through a bounded, single-flight worker
that talks to the local ucode bridge over stdin/stdout. The HTTP request returns
within the UFI client timeout while the owner operation continues in memory.
"""
from __future__ import annotations

import base64
import binascii
from collections import OrderedDict
import copy
import json
import secrets
import subprocess
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple


MARKER = "NX302J_HOTSPOT_UFI_OVERLAY_V1"
UCODE_PATH = "/usr/bin/ucode"
BRIDGE_PATH = "/usr/libexec/unisoc-modem/hotspot-bridge.uc"
FIELD_TIMEOUT_SECONDS = 3.0
ACTION_TIMEOUT_SECONDS = 90.0
SYNC_WAIT_SECONDS = 1.0
POLL_AFTER_MS = 500
MAX_JOBS = 32
JOB_TTL_SECONDS = 300.0
MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 128 * 1024

HOTSPOT_QUERIES = frozenset(("queryWiFiModuleSwitch", "queryAccessPointInfo"))
HOTSPOT_ACTIONS = frozenset(("switchWiFiModule", "switchWiFiChip", "setAccessPointInfo"))

_QUERY_ORDER = (
    ("queryWiFiModuleSwitch", "WiFiModuleSwitch"),
    ("queryAccessPointInfo", "ResponseList"),
)
_AP_STRING_FIELDS = (
    "AccessPointSwitchStatus",
    "ChipIndex",
    "SSID",
    "Password",
    "AuthMode",
    "ApMaxStationNumber",
    "ApBroadcastDisabled",
    "ApIsolate",
    "QrImageUrl",
)
_AP_FIELDS = frozenset((*_AP_STRING_FIELDS, "AccessPointIndex"))
_AUTH_MODES = frozenset(("OPEN", "WPA2PSK"))
_ACTION_DONE = frozenset(("succeeded", "failed", "unknown"))


class NxHotspotError(Exception):
    """A safe, user-visible NX302J hotspot compatibility failure."""

    def __init__(self, message: str, status: int = 500, *,
                 retryable: bool = False, unknown: bool = False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.retryable = retryable
        self.unknown = unknown


def _has_control(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _secret_values(form: Dict[str, Any]) -> List[str]:
    values: List[str] = []
    encoded = form.get("Password")
    if isinstance(encoded, str) and encoded:
        values.append(encoded)
        try:
            decoded = base64.b64decode(encoded.encode("ascii"), validate=True).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError, ValueError, binascii.Error):
            decoded = ""
        if decoded and decoded not in values:
            values.append(decoded)
    return values


def _safe_error(value: Any, fallback: str, secrets: Iterable[str] = ()) -> str:
    if not isinstance(value, str):
        return fallback
    message = value.strip()
    if not message or len(message) > 200 or _has_control(message):
        return fallback
    for secret in secrets:
        if secret and secret in message:
            return fallback
    return message


def _encode_request(payload: Dict[str, Any]) -> bytes:
    try:
        request = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise NxHotspotError("NX302J 热点请求参数无效") from None
    if len(request) > MAX_REQUEST_BYTES:
        raise NxHotspotError("NX302J 热点请求参数无效")
    return request


def _invoke_encoded(request: bytes, fallback: str,
                    secret_values: Iterable[str] = (), *,
                    timeout: float,
                    timeout_error: Optional[str] = None,
                    unknown_on_timeout: bool = False) -> Dict[str, Any]:
    try:
        completed = subprocess.run(
            [UCODE_PATH, BRIDGE_PATH],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        raise NxHotspotError(
            timeout_error or fallback,
            503,
            retryable=True,
            unknown=unknown_on_timeout,
        ) from None
    except (OSError, subprocess.SubprocessError):
        raise NxHotspotError(fallback, 503, retryable=True) from None

    if completed.returncode != 0 or len(completed.stdout or b"") > MAX_RESPONSE_BYTES:
        raise NxHotspotError(fallback)
    try:
        reply = json.loads((completed.stdout or b"").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NxHotspotError(fallback) from None
    if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
        raise NxHotspotError(fallback)
    if reply["ok"] is False:
        raise NxHotspotError(
            _safe_error(reply.get("error"), fallback, secret_values))
    data = reply.get("data")
    if not isinstance(data, dict):
        raise NxHotspotError(fallback)
    return data


def _invoke(payload: Dict[str, Any], fallback: str,
            secret_values: Iterable[str] = (), *,
            timeout: float,
            timeout_error: Optional[str] = None,
            unknown_on_timeout: bool = False) -> Dict[str, Any]:
    return _invoke_encoded(
        _encode_request(payload),
        fallback,
        secret_values,
        timeout=timeout,
        timeout_error=timeout_error,
        unknown_on_timeout=unknown_on_timeout,
    )


def _valid_text(value: Any, *, maximum: int = 256) -> bool:
    return (isinstance(value, str) and len(value) <= maximum and not _has_control(value))


def _valid_base64(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if not value:
        return True
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
        return base64.b64encode(raw).decode("ascii") == value
    except (UnicodeEncodeError, ValueError, binascii.Error):
        return False


def _validate_fields(data: Dict[str, Any]) -> None:
    switch = data.get("WiFiModuleSwitch")
    items = data.get("ResponseList")
    if switch not in ("0", "1") or not isinstance(items, list) or len(items) > 4:
        raise NxHotspotError("NX302J 热点状态格式无效")
    indexes = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != _AP_FIELDS:
            raise NxHotspotError("NX302J 热点状态格式无效")
        for key in _AP_STRING_FIELDS:
            if not _valid_text(item.get(key), maximum=512):
                raise NxHotspotError("NX302J 热点状态格式无效")
        index = item.get("AccessPointIndex")
        if type(index) is not int or index < 0 or index in indexes:
            raise NxHotspotError("NX302J 热点状态格式无效")
        indexes.add(index)
        if (item["AccessPointSwitchStatus"] != switch or
                item["ChipIndex"] not in ("0", "1") or
                item["ApBroadcastDisabled"] not in ("0", "1") or
                item["ApIsolate"] not in ("0", "1")):
            raise NxHotspotError("NX302J 热点状态格式无效")
        if (not item["ApMaxStationNumber"].isdigit() or
                not 1 <= int(item["ApMaxStationNumber"]) <= 64 or
                item["AuthMode"] not in _AUTH_MODES or
                not _valid_base64(item["Password"])):
            raise NxHotspotError("NX302J 热点状态格式无效")
        ssid = item["SSID"]
        if (not 1 <= len(ssid.encode("utf-8")) <= 32 or
                ssid != ssid.strip()):
            raise NxHotspotError("NX302J 热点状态格式无效")
        raw_key = base64.b64decode(item["Password"].encode("ascii"))
        if item["AuthMode"] == "OPEN" and raw_key:
            raise NxHotspotError("NX302J 热点状态格式无效")
        if item["AuthMode"] == "WPA2PSK" and not raw_key:
            raise NxHotspotError("NX302J 热点状态格式无效")
        if raw_key and (
                not 8 <= len(raw_key) <= 63 or
                any(byte < 32 or byte > 126 for byte in raw_key) or
                raw_key.strip() != raw_key):
            raise NxHotspotError("NX302J 热点状态格式无效")
        qr_path = item["QrImageUrl"]
        if not qr_path.startswith("/") or qr_path.startswith("//") or "\\" in qr_path:
            raise NxHotspotError("NX302J 热点状态格式无效")


class _ActionJob:
    __slots__ = (
        "job_id", "action", "state", "created_at", "started_at",
        "finished_at", "error", "status", "retryable", "_request",
        "_secret_values",
    )

    def __init__(self, job_id: str, action: str, request: bytes,
                 secret_values: Tuple[str, ...]):
        self.job_id = job_id
        self.action = action
        self.state = "pending"
        self.created_at = time.monotonic()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.error: Optional[str] = None
        self.status = 500
        self.retryable = True
        self._request = request
        self._secret_values = secret_values

    @property
    def completed(self) -> bool:
        return self.state in _ACTION_DONE


class ActionManager:
    """Single-flight, bounded action runner with process-local job records."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._jobs: "OrderedDict[str, _ActionJob]" = OrderedDict()
        self._active: Optional[str] = None
        self._fields_cache: Optional[Dict[str, Any]] = None

    def _prune_locked(self, now: float) -> None:
        cutoff = now - JOB_TTL_SECONDS
        for job_id in list(self._jobs):
            if job_id == self._active:
                continue
            job = self._jobs[job_id]
            if job.finished_at is not None and job.finished_at < cutoff:
                del self._jobs[job_id]
        while len(self._jobs) > MAX_JOBS:
            removed = False
            for job_id in list(self._jobs):
                if job_id == self._active:
                    continue
                del self._jobs[job_id]
                removed = True
                break
            if not removed:
                break

    def remember_fields(self, data: Dict[str, Any]) -> None:
        with self._condition:
            self._fields_cache = copy.deepcopy(data)

    def active_cached_fields(self) -> Optional[Dict[str, Any]]:
        with self._condition:
            if self._active is None or self._fields_cache is None:
                return None
            return copy.deepcopy(self._fields_cache)

    def _run(self, job: _ActionJob, fallback: str) -> None:
        with self._condition:
            job.state = "running"
            job.started_at = time.monotonic()
            self._condition.notify_all()
        try:
            data = _invoke_encoded(
                job._request,
                fallback,
                job._secret_values,
                timeout=ACTION_TIMEOUT_SECONDS,
                timeout_error="NX302J 热点操作结果未确认",
                unknown_on_timeout=True,
            )
            if data != {"result": "success"}:
                raise NxHotspotError("NX302J 热点操作失败")
            with self._condition:
                job.state = "succeeded"
                job.retryable = False
        except NxHotspotError as exc:
            with self._condition:
                job.state = "unknown" if exc.unknown else "failed"
                job.error = exc.message
                job.status = exc.status
                job.retryable = exc.retryable
        except Exception:
            with self._condition:
                job.state = "failed"
                job.error = "NX302J 热点操作失败"
                job.status = 500
                job.retryable = True
        finally:
            with self._condition:
                job._request = b""
                job._secret_values = ()
                job.finished_at = time.monotonic()
                if self._active == job.job_id:
                    self._active = None
                self._condition.notify_all()

    def submit(self, request: bytes, action: str,
               secret_values: Iterable[str], fallback: str) -> str:
        now = time.monotonic()
        with self._condition:
            self._prune_locked(now)
            if self._active is not None:
                existing = self._jobs.get(self._active)
                if existing is not None and existing._request == request:
                    return existing.job_id
                raise NxHotspotError(
                    "热点操作进行中，请等待当前操作完成",
                    409,
                    retryable=True,
                )
            job_id = secrets.token_hex(8)
            while job_id in self._jobs:
                job_id = secrets.token_hex(8)
            job = _ActionJob(job_id, action, request, tuple(secret_values))
            self._jobs[job_id] = job
            self._active = job_id
            worker = threading.Thread(
                target=self._run,
                args=(job, fallback),
                name="nx-hotspot-action",
                daemon=True,
            )
            worker.start()
            return job_id

    def _snapshot_locked(self, job: _ActionJob, now: float) -> Dict[str, Any]:
        completed = job.completed
        end = job.finished_at if completed and job.finished_at is not None else now
        result: Dict[str, Any] = {
            "job_id": job.job_id,
            "action": job.action,
            "state": job.state,
            "completed": completed,
            "retryable": job.retryable if completed else True,
            "poll_after_ms": 0 if completed else POLL_AFTER_MS,
            "elapsed_ms": max(0, int((end - job.created_at) * 1000)),
        }
        if job.error:
            result["error"] = job.error
        return result

    def wait_snapshot(self, job_id: str, timeout: float) -> Tuple[Dict[str, Any], int]:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            job = self._jobs.get(job_id)
            if job is None:
                raise NxHotspotError("热点操作记录不存在", 404)
            while not job.completed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            return self._snapshot_locked(job, time.monotonic()), job.status

    def status(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        now = time.monotonic()
        with self._condition:
            self._prune_locked(now)
            job = None
            if job_id is None:
                if self._active is not None:
                    job = self._jobs.get(self._active)
                elif self._jobs:
                    job = next(reversed(self._jobs.values()))
            else:
                job = self._jobs.get(job_id)
                if job is None:
                    raise NxHotspotError("热点操作记录不存在", 404)
            if job is None:
                return {
                    "job_id": None,
                    "action": None,
                    "state": "idle",
                    "completed": True,
                    "retryable": False,
                    "poll_after_ms": 0,
                    "elapsed_ms": 0,
                }
            return self._snapshot_locked(job, now)


_ACTIONS = ActionManager()


def _select_fields(data: Dict[str, Any], requested: Iterable[str]) -> Dict[str, Any]:
    wanted = set(requested)
    result: Dict[str, Any] = {}
    for query, field in _QUERY_ORDER:
        if query in wanted:
            result[field] = copy.deepcopy(data[field])
    return result


def hotspot_fields(names: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Return UFI-TOOLS top-level fields within the five-second client bound."""
    if names is None:
        requested = [name for name, _field in _QUERY_ORDER]
    else:
        requested = []
        for name in names:
            if name not in HOTSPOT_QUERIES:
                raise NxHotspotError("NX302J 热点查询字段无效")
            if name not in requested:
                requested.append(name)
    if not requested:
        raise NxHotspotError("NX302J 热点查询字段无效")

    cached = _ACTIONS.active_cached_fields()
    if cached is not None:
        return _select_fields(cached, requested)

    data = _invoke(
        {"op": "fields"},
        "NX302J 热点状态读取失败",
        timeout=FIELD_TIMEOUT_SECONDS,
        timeout_error="NX302J 热点状态读取超时",
    )
    _validate_fields(data)
    _ACTIONS.remember_fields(data)
    return _select_fields(data, requested)


def _action_result(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    job_id = snapshot["job_id"]
    return {
        "result": "success",
        "accepted": True,
        "job_id": job_id,
        "state": snapshot["state"],
        "completed": snapshot["completed"],
        "retryable": snapshot["retryable"],
        "poll_after_ms": snapshot["poll_after_ms"],
        "status_url": "/api/linux/hotspot-status?job_id=" + job_id,
    }


def hotspot_action(form: Dict[str, Any]) -> Dict[str, Any]:
    """Accept one supported UFI hotspot action and return progress metadata."""
    action = form.get("action") if isinstance(form, dict) else None
    if not isinstance(action, str) or action not in HOTSPOT_ACTIONS:
        raise NxHotspotError("NX302J 不支持的热点操作")
    secret_values = tuple(_secret_values(form))
    request = _encode_request({"op": "action", "form": form})
    job_id = _ACTIONS.submit(
        request,
        action,
        secret_values,
        "NX302J 热点操作失败",
    )
    snapshot, status_code = _ACTIONS.wait_snapshot(job_id, SYNC_WAIT_SECONDS)
    if snapshot["completed"] and snapshot["state"] != "succeeded":
        raise NxHotspotError(
            snapshot.get("error", "NX302J 热点操作失败"),
            status_code,
            retryable=bool(snapshot.get("retryable")),
            unknown=snapshot["state"] == "unknown",
        )
    return _action_result(snapshot)


def hotspot_status(job_id: Optional[str] = None) -> Dict[str, Any]:
    """Return bounded, secret-free progress for an accepted action."""
    if job_id is not None:
        if not isinstance(job_id, str) or len(job_id) > 64 or _has_control(job_id):
            raise NxHotspotError("热点操作标识无效", 400)
        if not job_id:
            job_id = None
    return _ACTIONS.status(job_id)
