#!/usr/bin/python3
"""NX302J adapter for the e5-cpu rpcd object.

The public RPC contract matches e5-linux e12e6b0. CPU and thermal state come
from mu300dash.cpu_get/cpu_apply, and boot-only voltage state comes from
mu300dash.cpu_voltage_get/cpu_voltage_save.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys


METHODS = {
    "get": {},
    "apply": {"changes": {}, "persist": True},
    "reset": {},
}
BACKEND_OBJECT = "mu300dash"
BACKEND_METHODS = {
    "cpu_get",
    "cpu_apply",
    "cpu_voltage_get",
    "cpu_voltage_save",
}
DEVICE_ID = "nx302j"
DEVICE_FILE = Path("/run/mu300/device")
LOCK_FILE = Path("/run/e5-cpu-compat.lock")
UBUS_TIMEOUT = 10

POLICY_RE = re.compile(r"policy[0-9]+")
ZONE_RE = re.compile(r"thermal_zone[0-9]+")
THERMAL_ZONE = "soc-thmzone"
THERMAL_LIMITS = {0: (40000, 70000), 1: (41000, 85000)}
THERMAL_STEP = 1000
CRITICAL_TRIP = 2
CRITICAL_TEMP = 110000
VOLTAGE_MIN = -50000
VOLTAGE_MAX = 25000
VOLTAGE_STEP = 3125


class CompatError(ValueError):
    """A rejected request or failed compatibility-layer operation."""


class BackendError(CompatError):
    """An unavailable or failed mu300dash backend."""


def _is_int(value):
    return type(value) is int


def _is_ok(value):
    return value is True or (_is_int(value) and value == 1)


def _clean_error(value, fallback):
    text = str(value or fallback).replace("\r", " ").replace("\n", " ").strip()
    return text[:500] or fallback


def _int_or_none(value):
    return value if _is_int(value) else None


def _unique_ints(value, label):
    if not isinstance(value, list):
        raise BackendError(f"{label}: expected array")
    values = []
    for item in value:
        if not _is_int(item):
            raise BackendError(f"{label}: expected integer array")
        values.append(item)
    return sorted(set(values))


def _strings(value, label):
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise BackendError(f"{label}: expected string array")
    return list(value)


class UbusBackend:
    """Invoke the existing mu300dash ubus object without a shell."""

    def __init__(self, executable="ubus", timeout=UBUS_TIMEOUT):
        self.executable = executable
        self.timeout = timeout

    def call(self, method, params=None):
        if method not in BACKEND_METHODS:
            raise BackendError("Backend method is not allowed")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise BackendError("Backend parameters must be an object")
        command = [
            self.executable,
            "-t",
            str(self.timeout),
            "call",
            BACKEND_OBJECT,
            method,
            json.dumps(params, separators=(",", ":"), ensure_ascii=False),
        ]
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout + 2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BackendError(f"{BACKEND_OBJECT}.{method} unavailable") from exc
        stdout = process.stdout.strip()
        if stdout:
            try:
                reply = json.loads(stdout)
            except (TypeError, ValueError):
                reply = None
            if isinstance(reply, dict):
                return reply
        detail = _clean_error(
            process.stderr or process.stdout,
            f"exit status {process.returncode}",
        )
        raise BackendError(f"{BACKEND_OBJECT}.{method} failed: {detail}")


@contextmanager
def exclusive_lock(path=LOCK_FILE):
    """Serialize compatibility-layer writes across rpcd helper processes."""
    import fcntl

    try:
        descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise CompatError("CPU control lock unavailable") from exc
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _backend_ok(reply, label):
    if not isinstance(reply, dict):
        raise BackendError(f"{label}: invalid response")
    if not _is_ok(reply.get("ok")):
        raise BackendError(_clean_error(reply.get("error"), f"{label} failed"))
    return reply


def _normalise_policies(raw):
    if not isinstance(raw, list):
        raise BackendError("mu300dash.cpu_get: policies must be an array")
    result = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise BackendError("mu300dash.cpu_get: invalid policy entry")
        policy_id = item.get("id")
        if not isinstance(policy_id, str) or not POLICY_RE.fullmatch(policy_id):
            raise BackendError("mu300dash.cpu_get: invalid policy id")
        if policy_id in seen:
            raise BackendError("mu300dash.cpu_get: duplicate policy id")
        seen.add(policy_id)
        low = _int_or_none(item.get("min"))
        high = _int_or_none(item.get("max"))
        effective_low = _int_or_none(item.get("effective_min"))
        effective_high = _int_or_none(item.get("effective_max"))
        result.append(
            {
                "id": policy_id,
                "cpus": item.get("cpus") if isinstance(item.get("cpus"), str) else "",
                "writable": item.get("writable") is True,
                "driver": item.get("driver") if isinstance(item.get("driver"), str) else "",
                "current": _int_or_none(item.get("current")),
                "min": low,
                "max": high,
                "effective_min": effective_low if effective_low is not None else low,
                "effective_max": effective_high if effective_high is not None else high,
                "hardware_min": _int_or_none(item.get("hardware_min")),
                "hardware_max": _int_or_none(item.get("hardware_max")),
                "frequencies": _unique_ints(
                    item.get("frequencies", []),
                    f"mu300dash.cpu_get: {policy_id}.frequencies",
                ),
                "governor": item.get("governor") if isinstance(item.get("governor"), str) else "",
                "governors": _strings(
                    item.get("governors", []),
                    f"mu300dash.cpu_get: {policy_id}.governors",
                ),
                "voltages": [],
                "voltage_domain": None,
                "voltage_offset": None,
                "voltage_next": None,
                "voltage_boot_writable": False,
                "voltage_actual": None,
                "sram_voltage_actual": None,
            }
        )
    return result


def _normalise_zones(raw):
    if not isinstance(raw, list):
        raise BackendError("mu300dash.cpu_get: zones must be an array")
    zones = []
    for zone in raw:
        if not isinstance(zone, dict):
            raise BackendError("mu300dash.cpu_get: invalid thermal zone")
        zone_id = zone.get("id")
        if not isinstance(zone_id, str) or not ZONE_RE.fullmatch(zone_id):
            raise BackendError("mu300dash.cpu_get: invalid thermal zone id")
        raw_trips = zone.get("trips", [])
        if not isinstance(raw_trips, list):
            raise BackendError("mu300dash.cpu_get: invalid thermal trips")
        trips = []
        for raw_trip in raw_trips:
            if not isinstance(raw_trip, dict) or not _is_int(raw_trip.get("id")):
                raise BackendError("mu300dash.cpu_get: invalid thermal trip")
            kind = raw_trip.get("type")
            if not isinstance(kind, str):
                raise BackendError("mu300dash.cpu_get: invalid thermal trip type")
            trips.append(
                {
                    "id": raw_trip["id"],
                    "type": kind,
                    "temp": _int_or_none(raw_trip.get("temp")),
                    "throttles_cpu": raw_trip.get("throttles_cpu") is True,
                    "hysteresis": _int_or_none(raw_trip.get("hysteresis")),
                    "writable": raw_trip.get("writable") is True,
                }
            )
        cooling = []
        raw_cooling = zone.get("cooling", [])
        if not isinstance(raw_cooling, list):
            raise BackendError("mu300dash.cpu_get: invalid cooling devices")
        for device in raw_cooling:
            if not isinstance(device, dict):
                continue
            kind = device.get("type")
            if not isinstance(kind, str) or not kind.startswith("cpufreq"):
                continue
            cooling.append(
                {
                    "type": kind,
                    "state": _int_or_none(device.get("state")),
                    "max_state": _int_or_none(device.get("max_state")),
                    "trip": _int_or_none(device.get("trip")),
                }
            )
        name = zone.get("name") if isinstance(zone.get("name"), str) else ""
        zones.append(
            {
                "id": zone_id,
                "name": name,
                "temp": _int_or_none(zone.get("temp")),
                "trips": trips,
                "cooling": cooling,
            }
        )

    soc_zones = [zone for zone in zones if zone["name"] == THERMAL_ZONE]
    eligible = None
    if len(soc_zones) == 1:
        candidate = soc_zones[0]
        by_id = {}
        duplicate = False
        for trip in candidate["trips"]:
            if trip["id"] in by_id:
                duplicate = True
            by_id[trip["id"]] = trip
        if not duplicate:
            trip0 = by_id.get(0)
            trip1 = by_id.get(1)
            trip2 = by_id.get(2)
            if (
                trip0 is not None
                and trip1 is not None
                and trip2 is not None
                and trip0["type"] == "passive"
                and trip1["type"] == "passive"
                and trip2["type"] == "critical"
                and trip2["temp"] == CRITICAL_TEMP
            ):
                eligible = candidate["id"]

    output = []
    for zone in zones:
        allow_controls = eligible == zone["id"]
        for trip in zone["trips"]:
            trip["writable"] = bool(
                allow_controls
                and trip["writable"]
                and trip["id"] in THERMAL_LIMITS
                and trip["type"] == "passive"
            )
            if trip["id"] == CRITICAL_TRIP:
                trip["writable"] = False
        zone["trips"].sort(key=lambda trip: trip["id"])
        if zone["trips"] or zone["cooling"]:
            output.append(zone)
    return output


def _empty_voltage(device_ok):
    return {
        "usable": False,
        "supported": False,
        "device_ok": device_ok,
        "domains": [],
        "by_policy": {},
        "offsets": None,
        "pending": False,
        "recovery": None,
    }


def _normalise_voltage(raw, device_ok):
    if not isinstance(raw, dict):
        return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid response"
    raw_domains = raw.get("domains", [])
    raw_offsets = raw.get("offsets", [0, 0, 0])
    if not isinstance(raw_domains, list):
        return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid domains"
    if (
        not isinstance(raw_offsets, list)
        or len(raw_offsets) != 3
        or any(not _is_int(value) for value in raw_offsets)
    ):
        return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid offsets"
    for value in raw_offsets:
        if value < VOLTAGE_MIN or value > VOLTAGE_MAX or value % VOLTAGE_STEP:
            return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: offsets out of range"

    domains = []
    by_policy = {}
    domain_ids = set()
    for item in raw_domains:
        if not isinstance(item, dict):
            return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid domain"
        domain_id = item.get("id")
        policy_id = item.get("policy")
        offset = item.get("offset")
        if (
            not _is_int(domain_id)
            or domain_id not in (0, 1, 2)
            or not isinstance(policy_id, str)
            or not POLICY_RE.fullmatch(policy_id)
            or not _is_int(offset)
            or domain_id in domain_ids
            or policy_id in by_policy
        ):
            return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid domain mapping"
        raw_table = item.get("table", [])
        if not isinstance(raw_table, list):
            return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid voltage table"
        table = []
        for pair in raw_table:
            if (
                not isinstance(pair, dict)
                or not _is_int(pair.get("khz"))
                or not _is_int(pair.get("uv"))
            ):
                return _empty_voltage(device_ok), "mu300dash.cpu_voltage_get: invalid voltage table"
            table.append({"khz": pair["khz"], "uv": pair["uv"]})
        domain = {
            "id": domain_id,
            "policy": policy_id,
            "cpus": item.get("cpus") if isinstance(item.get("cpus"), str) else "",
            "offset": offset,
            "table": table,
        }
        domains.append(domain)
        by_policy[policy_id] = domain
        domain_ids.add(domain_id)

    supported = bool(
        raw.get("supported") is True
        and device_ok
        and len(domains) == 3
        and domain_ids == {0, 1, 2}
    )
    pending_flag = raw.get("pending")
    if isinstance(pending_flag, bool):
        pending = pending_flag
    else:
        pending = any(
            domain["offset"] != raw_offsets[domain["id"]]
            for domain in domains
            if domain["id"] < len(raw_offsets)
        )
    recovery = raw.get("recovery")
    if recovery is not None and not isinstance(recovery, str):
        recovery = str(recovery)
    return (
        {
            "usable": True,
            "supported": supported,
            "device_ok": device_ok,
            "domains": domains,
            "by_policy": by_policy,
            "offsets": list(raw_offsets),
            "pending": pending,
            "recovery": recovery or None,
        },
        None,
    )


class CompatService:
    def __init__(
        self,
        backend=None,
        device_file=DEVICE_FILE,
        lock_file=LOCK_FILE,
        locker=None,
    ):
        self.backend = backend if backend is not None else UbusBackend()
        self.device_file = Path(device_file)
        self.lock_file = Path(lock_file)
        self._locker = locker

    def _lock(self):
        if self._locker is not None:
            return self._locker()
        return exclusive_lock(self.lock_file)

    def _device_ok(self):
        try:
            return self.device_file.read_text(encoding="utf-8").strip() == DEVICE_ID
        except (OSError, UnicodeError):
            return False

    def _require_device(self):
        if not self._device_ok():
            raise CompatError("CPU control is restricted to NX302J")

    def _backend_call(self, method, params=None):
        try:
            reply = self.backend.call(method, {} if params is None else params)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                _clean_error(str(exc), f"{BACKEND_OBJECT}.{method} unavailable")
            ) from exc
        return _backend_ok(reply, f"{BACKEND_OBJECT}.{method}")

    def _load_context(self, require_voltage=False):
        cpu_reply = self._backend_call("cpu_get")
        policies = _normalise_policies(cpu_reply.get("policies"))
        zones = _normalise_zones(cpu_reply.get("zones"))
        device_ok = self._device_ok()
        voltage_error = None
        try:
            voltage_reply = self._backend_call("cpu_voltage_get")
            voltage, voltage_error = _normalise_voltage(voltage_reply, device_ok)
        except BackendError as exc:
            if require_voltage:
                raise
            voltage_error = _clean_error(str(exc), "CPU voltage state is unavailable")
            voltage = _empty_voltage(device_ok)
        if require_voltage and voltage["offsets"] is None:
            raise CompatError(voltage_error or "CPU voltage state is unavailable")
        return {
            "policies": policies,
            "zones": zones,
            "persist": cpu_reply.get("persist") is True,
            "thermal_persist": cpu_reply.get("thermal_persist") is True,
            "voltage": voltage,
            "voltage_error": voltage_error,
            "device_ok": device_ok,
        }

    def _public_snapshot(self, context):
        policies = copy.deepcopy(context["policies"])
        voltage = context["voltage"]
        if voltage["usable"]:
            offsets = voltage["offsets"]
            for policy in policies:
                domain = voltage["by_policy"].get(policy["id"])
                if domain is None:
                    continue
                policy["voltages"] = copy.deepcopy(domain["table"])
                policy["voltage_domain"] = domain["id"]
                policy["voltage_offset"] = domain["offset"]
                policy["voltage_next"] = (
                    offsets[domain["id"]] if domain["id"] < len(offsets) else None
                )
                policy["voltage_boot_writable"] = bool(voltage["supported"])
        supported_any = any(
            policy["voltage_boot_writable"] is True for policy in policies
        )
        if supported_any:
            unavailable = None
        elif context["voltage_error"]:
            unavailable = context["voltage_error"]
        elif not context["device_ok"]:
            unavailable = "CPU voltage adjustment is restricted to NX302J"
        else:
            unavailable = "Boot voltage adjustment unavailable for this kernel/firmware"
        return {
            "ok": True,
            "available": bool(policies),
            "policies": policies,
            "zones": copy.deepcopy(context["zones"]),
            "persistent": bool(context["persist"] or context["thermal_persist"]),
            "voltage_writable": False,
            "voltage_boot_writable": supported_any,
            "voltage_reboot_required": bool(
                voltage["usable"] and voltage["pending"]
            ),
            "voltage_min": VOLTAGE_MIN,
            "voltage_max": VOLTAGE_MAX,
            "voltage_step": VOLTAGE_STEP,
            "voltage_unavailable_reason": unavailable,
            "voltage_error": voltage["recovery"] if voltage["usable"] else None,
            "overclock_available": False,
            "last_boot_error": None,
        }

    def get(self):
        return self._public_snapshot(self._load_context(require_voltage=False))

    @staticmethod
    def _validate_voltage_value(value):
        if (
            not _is_int(value)
            or value < VOLTAGE_MIN
            or value > VOLTAGE_MAX
            or value % VOLTAGE_STEP
        ):
            raise CompatError(
                "Voltage offset must be -50000..25000 uV in 3125 uV steps"
            )

    def _validate_policy_changes(self, before, context, items):
        if not isinstance(items, list) or len(items) > 32:
            raise CompatError("Invalid CPU policy changes")
        allowed = {"id", "cpus", "min", "max", "governor", "voltage_next"}
        by_id = {policy["id"]: policy for policy in before["policies"]}
        seen = set()
        changes = []
        voltage_assignments = {}
        voltage_requested = False
        voltage = context["voltage"]

        for item in items:
            if not isinstance(item, dict) or not set(item).issubset(allowed):
                raise CompatError("Invalid CPU policy")
            policy_id = item.get("id")
            if (
                not isinstance(policy_id, str)
                or not POLICY_RE.fullmatch(policy_id)
                or policy_id not in by_id
                or policy_id in seen
            ):
                raise CompatError("CPU policy missing or repeated")
            seen.add(policy_id)
            current = by_id[policy_id]
            if current.get("writable") is not True:
                raise CompatError(
                    "CPU policy is offline; enable its cores before changing frequency"
                )
            if "cpus" in item and item["cpus"] != current["cpus"]:
                raise CompatError("CPU topology changed; reset saved settings")

            low = item.get("min", current["min"])
            high = item.get("max", current["max"])
            governor = item.get("governor", current["governor"])
            if not _is_int(low) or not _is_int(high):
                raise CompatError("Choose supported frequencies with minimum <= maximum")
            frequencies = current["frequencies"]
            hardware_low = current["hardware_min"]
            hardware_high = current["hardware_max"]
            if (
                not frequencies
                or low not in frequencies
                or high not in frequencies
                or low > high
                or not _is_int(hardware_low)
                or not _is_int(hardware_high)
                or low < hardware_low
                or high > hardware_high
            ):
                raise CompatError("Choose supported frequencies with minimum <= maximum")
            if not isinstance(governor, str) or governor not in current["governors"]:
                raise CompatError("Governor unavailable")

            if "voltage_next" in item:
                value = item["voltage_next"]
                self._validate_voltage_value(value)
                if not voltage["usable"] or voltage["offsets"] is None:
                    raise CompatError("CPU voltage state is unavailable")
                domain = voltage["by_policy"].get(policy_id)
                if domain is None:
                    raise CompatError("Boot voltage adjustment unavailable for this policy")
                if value != 0 and not (
                    voltage["supported"] and voltage["device_ok"]
                ):
                    raise CompatError(
                        "Boot voltage adjustment unavailable for this kernel/firmware"
                    )
                domain_id = domain["id"]
                if (
                    domain_id in voltage_assignments
                    and voltage_assignments[domain_id] != value
                ):
                    raise CompatError("Conflicting voltage offsets for one domain")
                voltage_assignments[domain_id] = value
                voltage_requested = True

            changes.append(
                {
                    "id": policy_id,
                    "cpus": current["cpus"],
                    "min": low,
                    "max": high,
                    "governor": governor,
                }
            )
        return changes, voltage_assignments, voltage_requested

    @staticmethod
    def _validate_thermal_changes(before, items):
        if not isinstance(items, list) or len(items) > 128:
            raise CompatError("Invalid thermal setting")
        if not items:
            return []
        zones = [zone for zone in before["zones"] if zone["name"] == THERMAL_ZONE]
        if len(zones) != 1:
            raise CompatError("CPU thermal zone unavailable or ambiguous")
        zone = zones[0]
        trips = {}
        for trip in zone["trips"]:
            trips.setdefault(trip["id"], []).append(trip)
        for trip_id in (0, 1, CRITICAL_TRIP):
            if len(trips.get(trip_id, [])) != 1:
                raise CompatError("CPU thermal trips unavailable or ambiguous")
        critical = trips[CRITICAL_TRIP][0]
        if critical["type"] != "critical" or critical["temp"] != CRITICAL_TEMP:
            raise CompatError("Critical thermal protection is not in the expected state")
        if trips[0][0]["type"] != "passive" or trips[1][0]["type"] != "passive":
            raise CompatError("Only passive CPU thermal trips may be changed")

        proposed = {}
        changes = []
        for item in items:
            if not isinstance(item, dict) or set(item) != {"zone", "trip", "temp"}:
                raise CompatError("Invalid thermal setting")
            if item["zone"] != THERMAL_ZONE:
                raise CompatError("CPU thermal zone unavailable or ambiguous")
            trip_id = item["trip"]
            temp = item["temp"]
            if not _is_int(trip_id) or trip_id not in THERMAL_LIMITS:
                raise CompatError("Only trip 0 and trip 1 may be changed")
            if not _is_int(temp) or temp % THERMAL_STEP:
                raise CompatError("Temperature must use 1 C steps within the protected range")
            lower, upper = THERMAL_LIMITS[trip_id]
            if not lower <= temp <= upper:
                raise CompatError("Temperature must use 1 C steps within the protected range")
            trip = trips[trip_id][0]
            if trip["writable"] is not True or trip_id not in THERMAL_LIMITS:
                raise CompatError("Only writable passive CPU trips may be changed")
            if trip_id in proposed:
                raise CompatError("Thermal trip repeated")
            proposed[trip_id] = temp
            changes.append({"zone": THERMAL_ZONE, "trip": trip_id, "temp": temp})

        temps = {
            0: proposed.get(0, trips[0][0]["temp"]),
            1: proposed.get(1, trips[1][0]["temp"]),
        }
        if not _is_int(temps[0]) or not _is_int(temps[1]):
            raise CompatError("CPU thermal trips unavailable or ambiguous")
        if not 40000 <= temps[0] <= 70000 or not 41000 <= temps[1] <= 85000:
            raise CompatError("Temperature must use 1 C steps within the protected range")
        if temps[0] >= temps[1]:
            raise CompatError("Passive trip temperatures must increase by at least 1 C")
        return changes

    @staticmethod
    def _configurable_frequency(before):
        result = []
        for policy in before["policies"]:
            if (
                policy["writable"] is True
                and _is_int(policy["min"])
                and _is_int(policy["max"])
                and policy["min"] <= policy["max"]
                and policy["min"] in policy["frequencies"]
                and policy["max"] in policy["frequencies"]
                and policy["governor"] in policy["governors"]
            ):
                result.append(
                    {
                        "id": policy["id"],
                        "cpus": policy["cpus"],
                        "min": policy["min"],
                        "max": policy["max"],
                        "governor": policy["governor"],
                    }
                )
        return result

    @staticmethod
    def _configurable_thermal(before, require_safe_ranges=False):
        zones = [zone for zone in before["zones"] if zone["name"] == THERMAL_ZONE]
        if len(zones) != 1:
            return []
        zone = zones[0]
        by_id = {}
        for trip in zone["trips"]:
            if trip["id"] in by_id:
                return []
            by_id[trip["id"]] = trip
        critical = by_id.get(CRITICAL_TRIP)
        if (
            critical is None
            or critical["type"] != "critical"
            or critical["temp"] != CRITICAL_TEMP
        ):
            return []
        result = []
        for trip_id in (0, 1):
            trip = by_id.get(trip_id)
            if trip is None or trip["writable"] is not True or not _is_int(trip["temp"]):
                continue
            if require_safe_ranges:
                lower, upper = THERMAL_LIMITS[trip_id]
                if not lower <= trip["temp"] <= upper:
                    return []
            result.append({"zone": THERMAL_ZONE, "trip": trip_id, "temp": trip["temp"]})
        return result

    def _cpu_apply(self, scope, payload):
        request = copy.deepcopy(payload)
        request["scope"] = scope
        encoded = json.dumps(request, separators=(",", ":"), ensure_ascii=False)
        return self._backend_call("cpu_apply", {"payload": encoded})

    def _voltage_save(self, offsets):
        encoded = json.dumps(
            {"offsets": list(offsets)}, separators=(",", ":"), ensure_ascii=False
        )
        return self._backend_call("cpu_voltage_save", {"payload": encoded})

    @staticmethod
    def _state_view(context):
        policies = {
            policy["id"]: (
                policy["cpus"],
                policy["writable"],
                policy["min"],
                policy["max"],
                policy["governor"],
            )
            for policy in context["policies"]
        }
        trips = {}
        for zone in context["zones"]:
            for trip in zone["trips"]:
                trips[(zone["id"], trip["id"])] = (
                    trip["type"],
                    trip["temp"],
                    trip["hysteresis"],
                    trip["throttles_cpu"],
                    trip["writable"],
                )
        voltage = context["voltage"]
        voltage_state = None
        if voltage["usable"] and voltage["offsets"] is not None:
            voltage_state = (
                tuple(domain["offset"] for domain in voltage["domains"]),
                tuple(voltage["offsets"]),
            )
        return policies, trips, voltage_state

    def _rollback(self, before_context, attempted):
        errors = []
        compare_voltage = "voltage" in attempted
        voltage = before_context["voltage"]

        if compare_voltage:
            try:
                self._voltage_save(voltage["offsets"])
            except CompatError as exc:
                errors.append(
                    "voltage rollback failed: "
                    + _clean_error(str(exc), "unknown error")
                )

        if "thermal" in attempted:
            changes = self._configurable_thermal(before_context)
            if changes:
                try:
                    self._cpu_apply(
                        "thermal",
                        {
                            "thermal": changes,
                            "persist": bool(before_context["thermal_persist"]),
                        },
                    )
                except CompatError as exc:
                    errors.append(
                        "thermal rollback failed: "
                        + _clean_error(str(exc), "unknown error")
                    )
            else:
                errors.append("thermal rollback state unavailable")

        if "frequency" in attempted:
            changes = self._configurable_frequency(before_context)
            if changes:
                try:
                    self._cpu_apply(
                        "frequency",
                        {
                            "changes": changes,
                            "persist": bool(before_context["persist"]),
                        },
                    )
                except CompatError as exc:
                    errors.append(
                        "frequency rollback failed: "
                        + _clean_error(str(exc), "unknown error")
                    )
            else:
                errors.append("frequency rollback state unavailable")

        try:
            after_context = self._load_context(require_voltage=compare_voltage)
        except CompatError as exc:
            errors.append(
                "rollback state could not be read back: "
                + _clean_error(str(exc), "unknown error")
            )
            return errors

        before_policies, before_trips, before_voltage = self._state_view(
            before_context
        )
        after_policies, after_trips, after_voltage = self._state_view(after_context)
        differences = []
        if before_policies != after_policies:
            differences.append("frequency")
        if before_trips != after_trips:
            differences.append("thermal")
        if before_context["persist"] != after_context["persist"]:
            differences.append("frequency-persistence")
        if before_context["thermal_persist"] != after_context["thermal_persist"]:
            differences.append("thermal-persistence")
        if compare_voltage and before_voltage != after_voltage:
            differences.append("voltage")
        if differences:
            errors.append("state mismatch: " + ",".join(differences))
        else:
            return []
        return errors

    def apply(self, changes, persist=None):
        if not isinstance(changes, dict) or not set(changes).issubset(
            {"policies", "thermal"}
        ):
            raise CompatError("Unknown CPU setting")
        if persist is not None and type(persist) is not bool:
            raise CompatError("Invalid persistence flag")
        if "policies" in changes and not isinstance(changes["policies"], list):
            raise CompatError("Invalid CPU policy changes")
        if "thermal" in changes and not isinstance(changes["thermal"], list):
            raise CompatError("Invalid thermal setting")

        self._require_device()
        with self._lock():
            before_context = self._load_context(require_voltage=False)
            before = self._public_snapshot(before_context)
            frequency_changes, voltage_assignments, voltage_requested = (
                self._validate_policy_changes(
                    before,
                    before_context,
                    changes.get("policies", []),
                )
            )
            thermal_changes = self._validate_thermal_changes(
                before,
                changes.get("thermal", []),
            )

            voltage = before_context["voltage"]
            offsets_before = voltage["offsets"]
            desired_offsets = None
            if voltage_requested:
                if offsets_before is None:
                    raise CompatError("CPU voltage state is unavailable")
                desired_offsets = list(offsets_before)
                for domain_id, value in voltage_assignments.items():
                    desired_offsets[domain_id] = value

            frequency_config = self._configurable_frequency(before)
            thermal_config = self._configurable_thermal(
                before, require_safe_ranges=True
            )
            existing_persistent = bool(
                before_context["persist"] or before_context["thermal_persist"]
            )
            desired_persist = (
                existing_persistent if persist is None else bool(persist)
            )
            refresh_persistence = bool(
                (persist is True) or (persist is None and existing_persistent)
            )

            if persist is False and before_context["persist"] and not frequency_config:
                raise CompatError(
                    "Cannot clear saved frequency settings while all CPU policies are offline"
                )
            if (
                persist is False
                and before_context["thermal_persist"]
                and not thermal_config
            ):
                raise CompatError(
                    "Cannot clear saved thermal settings while CPU trips are unavailable"
                )
            if (
                refresh_persistence
                and before_context["persist"]
                and not frequency_config
            ):
                raise CompatError("Saved frequency settings cannot be refreshed")
            if (
                refresh_persistence
                and before_context["thermal_persist"]
                and not thermal_config
            ):
                raise CompatError("Saved thermal settings cannot be refreshed")
            if (
                persist is True
                and not frequency_config
                and not thermal_config
            ):
                raise CompatError("No writable CPU controls are available to persist")

            frequency_call = bool(frequency_changes) or bool(
                frequency_config
                and (refresh_persistence or before_context["persist"])
            )
            thermal_call = bool(thermal_changes) or bool(
                thermal_config
                and (refresh_persistence or before_context["thermal_persist"])
            )
            voltage_call = bool(
                voltage_requested
                and desired_offsets is not None
                and (
                    desired_offsets != offsets_before
                    or voltage["recovery"] is not None
                )
            )

            frequency_payload = frequency_changes or frequency_config
            thermal_payload = thermal_changes or thermal_config
            attempted = []
            try:
                if frequency_call:
                    attempted.append("frequency")
                    self._cpu_apply(
                        "frequency",
                        {
                            "changes": frequency_payload,
                            "persist": desired_persist,
                        },
                    )
                if thermal_call:
                    attempted.append("thermal")
                    self._cpu_apply(
                        "thermal",
                        {
                            "thermal": thermal_payload,
                            "persist": desired_persist,
                        },
                    )
                if voltage_call:
                    attempted.append("voltage")
                    self._voltage_save(desired_offsets)
            except CompatError as exc:
                failures = self._rollback(before_context, attempted)
                message = _clean_error(str(exc), "CPU apply failed")
                if failures:
                    raise CompatError(
                        f"{message}; rollback failed: {', '.join(failures)}"
                    ) from exc
                raise CompatError(message) from exc

            return self._public_snapshot(
                self._load_context(require_voltage=voltage_call)
            )

    def reset(self):
        self._require_device()
        with self._lock():
            before_context = self._load_context(require_voltage=False)
            before = self._public_snapshot(before_context)
            frequency_changes = self._configurable_frequency(before)
            thermal_changes = self._configurable_thermal(before)
            if before_context["persist"] and not frequency_changes:
                raise CompatError("Saved frequency settings cannot be reset")
            if before_context["thermal_persist"] and not thermal_changes:
                raise CompatError("Saved thermal settings cannot be reset")
            voltage = before_context["voltage"]
            offsets_before = voltage["offsets"] if voltage["usable"] else None
            voltage_reset = bool(
                offsets_before is not None and any(value != 0 for value in offsets_before)
            )
            if not frequency_changes and not thermal_changes and not voltage_reset:
                return before

            attempted = []
            try:
                if frequency_changes:
                    attempted.append("frequency")
                    self._cpu_apply("frequency", {"reset": True})
                if thermal_changes:
                    attempted.append("thermal")
                    self._cpu_apply("thermal", {"reset": True})
                if voltage_reset:
                    attempted.append("voltage")
                    self._voltage_save([0, 0, 0])
            except CompatError as exc:
                failures = self._rollback(before_context, attempted)
                message = _clean_error(str(exc), "CPU reset failed")
                if failures:
                    raise CompatError(
                        f"{message}; rollback failed: {', '.join(failures)}"
                    ) from exc
                raise CompatError(message) from exc

            return self._public_snapshot(
                self._load_context(require_voltage=voltage_reset)
            )


def handle_rpc(method, payload, service=None):
    service = service if service is not None else CompatService()
    if method == "get":
        return service.get()
    if method == "reset":
        return service.reset()
    if method == "apply":
        if not isinstance(payload, dict):
            return {"ok": False, "error": "Invalid JSON request"}
        return service.apply(
            payload.get("changes", {}),
            payload.get("persist"),
        )
    return {"ok": False, "error": "Unknown operation"}


def _write_json(stream, value):
    stream.write(
        json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n"
    )
    stream.flush()


def main(argv=None, stdin=None, stdout=None, service=None):
    args = list(sys.argv[1:] if argv is None else argv)
    input_stream = stdin if stdin is not None else sys.stdin
    output_stream = stdout if stdout is not None else sys.stdout
    if args == ["list"]:
        _write_json(output_stream, METHODS)
        return 0
    if len(args) != 2 or args[0] != "call" or args[1] not in METHODS:
        _write_json(output_stream, {"ok": False, "error": "Unknown operation"})
        return 0

    method = args[1]
    payload = {}
    if method == "apply":
        raw = input_stream.read()
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            _write_json(output_stream, {"ok": False, "error": "Invalid JSON request"})
            return 0
        if not isinstance(payload, dict):
            _write_json(output_stream, {"ok": False, "error": "Invalid JSON request"})
            return 0
    try:
        result = handle_rpc(method, payload, service=service)
    except Exception as exc:
        result = {
            "ok": False,
            "error": _clean_error(str(exc), "CPU control failed"),
        }
    _write_json(output_stream, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
