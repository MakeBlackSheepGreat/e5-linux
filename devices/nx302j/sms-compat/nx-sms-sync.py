#!/usr/bin/env python3
"""Import complete received SMS into the NX302J local SMS pool.

The LuCI SMS page and the information screen both read /etc/mu300/sms.  After
ModemManager took ownership of the modem AT ports, the legacy mu300-smsd can
no longer receive messages.  This service reads complete ModemManager objects
and reassembles raw SIM PDUs so concatenated messages are not stuck in the
ModemManager ``receiving`` state.  It deduplicates by decoded content, writes
new incoming messages atomically, and releases only locally durable SIM data
when storage approaches capacity.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any


POOL = Path(os.environ.get("NX_SMS_POOL", "/etc/mu300/sms"))
RUN = Path(os.environ.get("NX_SMS_RUN", "/run/nx-sms-sync"))
E5_SMS_INBOX = Path(os.environ.get("NX_E5_SMS_INBOX", "/etc/e5-sms/inbox.json"))
MMCLI = os.environ.get("NX_SMS_MMCLI", "mmcli")
INTERVAL = max(2, int(os.environ.get("NX_SMS_INTERVAL", "5")))
STATUS = RUN / "status.json"
POOL_LOCK = POOL / ".lock"
MMCLI_TIMEOUT = 10.0
SMS_PDU_PATH = Path(
    os.environ.get("NX_SMS_PDU", "/opt/nx-e5/sms_pdu.py")
)


class SyncError(RuntimeError):
    pass


def load_sms_pdu() -> Any:
    resolved = Path(__file__).resolve()
    candidates = [SMS_PDU_PATH, resolved.with_name("sms_pdu.py")]
    if len(resolved.parents) > 3:
        candidates.append(
            resolved.parents[3]
            / "openwrt"
            / "overlay"
            / "usr"
            / "lib"
            / "e5"
            / "sms_pdu.py"
        )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        specification = importlib.util.spec_from_file_location("nx_sms_pdu", candidate)
        if specification is None or specification.loader is None:
            continue
        module = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(module)
        return module
    return None


SMS_PDU = load_sms_pdu()


def atomic_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def pool_lock() -> None:
    POOL.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            POOL_LOCK.mkdir(mode=0o700)
            atomic_text(POOL_LOCK / "pid", f"{os.getpid()}\n")
            return
        except FileExistsError:
            try:
                pid = int((POOL_LOCK / "pid").read_text(encoding="utf-8").strip())
                command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(
                    b"\0", b" "
                )
            except (OSError, ValueError):
                pid = 0
                command = b""
            if pid > 0 and Path(f"/proc/{pid}").exists() and (
                b"mu300-sms" in command or b"nx-sms-sync" in command
            ):
                time.sleep(0.2)
                continue
            shutil.rmtree(POOL_LOCK, ignore_errors=True)


def pool_unlock() -> None:
    shutil.rmtree(POOL_LOCK, ignore_errors=True)


def mmcli_json(*args: str) -> dict[str, Any]:
    executable = shutil.which(MMCLI)
    if executable is None:
        raise SyncError("mmcli unavailable")
    try:
        result = subprocess.run(
            [executable, "-J", "-m", "any", f"--timeout={int(MMCLI_TIMEOUT)}", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=MMCLI_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise SyncError("mmcli failed") from error
    if result.returncode:
        raise SyncError("mmcli failed")
    try:
        value = json.loads(result.stdout)
    except (TypeError, ValueError) as error:
        raise SyncError("mmcli returned invalid JSON") from error
    if not isinstance(value, dict):
        raise SyncError("mmcli returned invalid data")
    return value


def mmcli_run(*args: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which(MMCLI)
    if executable is None:
        raise SyncError("mmcli unavailable")
    try:
        return subprocess.run(
            [executable, "-m", "any", f"--timeout={int(MMCLI_TIMEOUT)}", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=MMCLI_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise SyncError("mmcli failed") from error


def sms_ids() -> list[int]:
    data = mmcli_json("--messaging-list-sms")
    values = data.get("modem.messaging.sms")
    if values is None and isinstance(data.get("modem"), dict):
        values = data["modem"].get("messaging", {}).get("sms")
    if not isinstance(values, list):
        raise SyncError("SMS list unavailable")
    result: list[int] = []
    for path in values:
        if not isinstance(path, str):
            continue
        match = re.search(r"/SMS/([0-9]+)$", path)
        if match:
            result.append(int(match.group(1)))
    return sorted(set(result))


def storage_usage() -> dict[str, Any]:
    result = mmcli_run("--command=AT+CPMS?")
    if result.returncode:
        return {"store": None, "used": None, "total": None}
    match = re.search(
        r'\+CPMS:\s*"([^"]+)",\s*([0-9]+),\s*([0-9]+)', result.stdout
    )
    if not match:
        return {"store": None, "used": None, "total": None}
    return {
        "store": match.group(1),
        "used": int(match.group(2)),
        "total": int(match.group(3)),
    }


def cleanup_needed(storage: dict[str, Any]) -> bool:
    used, total = storage.get("used"), storage.get("total")
    if not isinstance(used, int) or not isinstance(total, int) or total <= 0:
        return False
    return used >= max(1, min(total - 5, int(total * 0.8)))


def delete_sms(identifier: int) -> bool:
    path = f"/org/freedesktop/ModemManager1/SMS/{identifier}"
    result = mmcli_run(f"--messaging-delete-sms={path}")
    return result.returncode == 0


def at_response_body(output: str) -> str:
    text = output.rstrip("\r\n")
    prefix = "response: '"
    if text.startswith(prefix):
        text = text[len(prefix):]
        if text.endswith("'"):
            text = text[:-1]
    elif text.startswith("response: "):
        text = text[len("response: "):]
    return text


def at_command_ok(result: subprocess.CompletedProcess[str]) -> bool:
    if result.returncode:
        return False
    body = at_response_body(result.stdout).upper()
    return not ("+CMS ERROR" in body or re.search(r"(^|\n)ERROR(\r?$|$)", body))


def sim_pdu_groups() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if SMS_PDU is None:
        raise SyncError("SMS PDU decoder unavailable")
    result = mmcli_run("--command=AT+CMGL=4")
    if result.returncode or "ERROR" in result.stdout.upper():
        raise SyncError("SIM SMS listing failed")
    parts, parse_errors = SMS_PDU.listing(at_response_body(result.stdout))
    return SMS_PDU.assemble(parts), parse_errors


def delete_sim_index(storage_index: int) -> bool:
    result = mmcli_run(f"--command=AT+CMGD={int(storage_index)}")
    return at_command_ok(result)


def normalize_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}", text):
        text += ":00"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}",
        text,
    ):
        return None
    return text.replace("T", " ", 1)


def read_sms(identifier: int) -> dict[str, Any] | None:
    data = mmcli_json("-s", str(identifier))
    sms = data.get("sms")
    if not isinstance(sms, dict):
        return None
    content = sms.get("content")
    properties = sms.get("properties")
    if not isinstance(content, dict) or not isinstance(properties, dict):
        return None
    if properties.get("state") != "received" or properties.get("pdu-type") != "deliver":
        return None
    number = content.get("number")
    text = content.get("text")
    timestamp = normalize_timestamp(properties.get("timestamp"))
    if not isinstance(number, str) or not number.strip() or not isinstance(text, str) or not text or timestamp is None:
        return None
    return {
        "id": identifier,
        "number": number.strip(),
        "text": text,
        "time": timestamp,
        "storage": properties.get("storage"),
    }


def read_e5_inbox() -> list[dict[str, Any]]:
    try:
        payload = json.loads(E5_SMS_INBOX.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        raise SyncError("e5-sms inbox is invalid")
    messages: list[dict[str, Any]] = []
    for item in payload["messages"]:
        if not isinstance(item, dict):
            continue
        direction = item.get("direction")
        state = item.get("state")
        if not (
            (direction == "in" and state == "received")
            or (direction == "out" and state == "sent")
        ):
            continue
        if item.get("deleted"):
            continue
        number = item.get("number")
        text = item.get("text")
        timestamp = normalize_timestamp(item.get("time"))
        if (
            not isinstance(number, str)
            or not number.strip()
            or not isinstance(text, str)
            or not text
            or timestamp is None
        ):
            continue
        messages.append(
            {
                "number": number.strip(),
                "text": text,
                "time": timestamp,
                "source": "e5-sms-receive",
                "storage": "sm",
                "direction": direction,
            }
        )
    return messages


def header_value(content: str, name: str) -> str | None:
    head = content.split("\n\n", 1)[0]
    for line in head.splitlines():
        key, separator, value = line.partition(": ")
        if separator and key == name:
            return value
    return None


def message_body(content: str) -> str:
    _, separator, body = content.partition("\n\n")
    if not separator:
        return ""
    return body.rstrip("\n")


def existing_messages() -> tuple[set[str], set[tuple[str, str, str]], set[str], int]:
    fingerprints: set[str] = set()
    exact: set[tuple[str, str, str]] = set()
    deleted: set[str] = set()
    maximum = 0
    folder = POOL / "msg"
    if folder.is_dir():
        for path in folder.iterdir():
            if not path.is_file() or not path.name.isdigit():
                continue
            maximum = max(maximum, int(path.name))
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            fingerprint = header_value(content, "mm_fingerprint")
            if fingerprint:
                fingerprints.add(fingerprint)
            sender = header_value(content, "from")
            timestamp = header_value(content, "scts")
            body = message_body(content)
            if sender is not None and timestamp is not None:
                exact.add((sender, timestamp, body))
    try:
        next_id = int((POOL / "next_id").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        next_id = maximum
    try:
        deleted = {
            line.strip()
            for line in (POOL / "deleted").read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    except OSError:
        deleted = set()
    return fingerprints, exact, deleted, max(maximum, next_id)


def mm_fingerprint(message: dict[str, Any]) -> str:
    value = "\0".join(
        (message["number"], message["time"], message["text"])
    ).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def legacy_fingerprint(message: dict[str, Any]) -> str:
    value = "|".join((message["number"], message["time"], message["text"]))
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def record(identifier: int, message: dict[str, Any], fingerprint: str) -> str:
    body = message["text"]
    legacy = legacy_fingerprint(message)
    raw_id = f"{identifier:06d}"
    source = message.get("source") or "modemmanager"
    mm_id = message.get("id")
    mm_id_text = "" if mm_id is None else str(mm_id)
    sim_index = message.get("sim_index") or ""
    outgoing = message.get("direction") == "out"
    direction = "dir: mo\nstatus: sent\n" if outgoing else "dir: mt\nstatus: unread\n"
    peer = f"to: {message['number']}\n" if outgoing else f"from: {message['number']}\n"
    return (
        f"id: {raw_id}\n"
        f"{direction}"
        f"{peer}"
        f"scts: {message['time']}\n"
        f"received: {int(time.time())}\n"
        f"source: {source}\n"
        f"sim_index: {sim_index}\n"
        "coding: text\n"
        f"fingerprint: {legacy}\n"
        f"length: {len(body.encode('utf-8'))}\n"
        f"mm_fingerprint: {fingerprint}\n"
        f"mm_id: {mm_id_text}\n"
        f"mm_storage: {message.get('storage') or ''}\n"
        "\n"
        f"{body}\n"
    )


def sync_once() -> dict[str, Any]:
    pool_lock()
    imported: list[int] = []
    pdu_imported: list[int] = []
    inbox_imported: list[int] = []
    durable_received: list[int] = []
    released: list[int] = []
    pdu_released: list[int] = []
    delete_errors = 0
    pdu_delete_errors = 0
    errors = 0
    try:
        fingerprints, exact, tombstones, next_id = existing_messages()
        ids = sms_ids()
        durable_mm_keys: set[tuple[str, str, str]] = set()
        for identifier in ids:
            try:
                message = read_sms(identifier)
                if message is None:
                    continue
                fingerprint = mm_fingerprint(message)
                legacy = legacy_fingerprint(message)
                key = (message["number"], message["time"], message["text"])
                if (
                    fingerprint in fingerprints
                    or fingerprint in tombstones
                    or legacy in tombstones
                    or key in exact
                ):
                    if fingerprint in fingerprints or key in exact:
                        durable_received.append(identifier)
                        durable_mm_keys.add(key)
                    continue
                next_id += 1
                raw_id = f"{next_id:06d}"
                folder = POOL / "msg"
                folder.mkdir(parents=True, exist_ok=True)
                atomic_text(folder / raw_id, record(next_id, message, fingerprint))
                atomic_text(POOL / "next_id", f"{next_id}\n")
                fingerprints.add(fingerprint)
                exact.add(key)
                durable_received.append(identifier)
                durable_mm_keys.add(key)
                imported.append(next_id)
            except (OSError, SyncError, UnicodeError):
                errors += 1
        inbox_messages: list[dict[str, Any]] = []
        try:
            inbox_messages = read_e5_inbox()
        except (OSError, SyncError, UnicodeError):
            errors += 1
        for message in inbox_messages:
            fingerprint = mm_fingerprint(message)
            legacy = legacy_fingerprint(message)
            key = (message["number"], message["time"], message["text"])
            if fingerprint in tombstones or legacy in tombstones:
                continue
            if fingerprint in fingerprints or key in exact:
                continue
            next_id += 1
            raw_id = f"{next_id:06d}"
            folder = POOL / "msg"
            folder.mkdir(parents=True, exist_ok=True)
            atomic_text(folder / raw_id, record(next_id, message, fingerprint))
            atomic_text(POOL / "next_id", f"{next_id}\n")
            fingerprints.add(fingerprint)
            exact.add(key)
            inbox_imported.append(next_id)
            imported.append(next_id)
        pdu_durable_indices: set[int] = set()
        pdu_complete = 0
        pdu_incomplete = 0
        pdu_parse_errors = 0
        try:
            groups, parse_errors = sim_pdu_groups()
            pdu_parse_errors = len(parse_errors)
        except Exception:
            groups = []
            errors += 1
        for group in groups:
            if group.get("state") != "received":
                pdu_incomplete += 1
                continue
            number = group.get("number")
            text = group.get("text")
            timestamp = normalize_timestamp(group.get("time"))
            if (
                not isinstance(number, str)
                or not number.strip()
                or not isinstance(text, str)
                or not text
                or timestamp is None
            ):
                pdu_parse_errors += 1
                continue
            parts = group.get("parts")
            if not isinstance(parts, list) or not parts:
                pdu_parse_errors += 1
                continue
            storage_indices = sorted(
                {
                    int(part["index"])
                    for part in parts
                    if isinstance(part, dict)
                    and isinstance(part.get("index"), int)
                    and part["index"] >= 0
                }
            )
            if len(storage_indices) != len(parts):
                pdu_parse_errors += 1
                continue
            pdu_complete += 1
            message = {
                "number": number.strip(),
                "text": text,
                "time": timestamp,
                "source": "sim-pdu",
                "storage": "sim",
                "sim_index": ",".join(str(index) for index in storage_indices),
            }
            fingerprint = mm_fingerprint(message)
            legacy = legacy_fingerprint(message)
            key = (message["number"], message["time"], message["text"])
            if fingerprint in tombstones or legacy in tombstones:
                continue
            if fingerprint not in fingerprints and key not in exact:
                next_id += 1
                raw_id = f"{next_id:06d}"
                folder = POOL / "msg"
                folder.mkdir(parents=True, exist_ok=True)
                atomic_text(folder / raw_id, record(next_id, message, fingerprint))
                atomic_text(POOL / "next_id", f"{next_id}\n")
                fingerprints.add(fingerprint)
                exact.add(key)
                pdu_imported.append(next_id)
                imported.append(next_id)
            if key not in durable_mm_keys:
                pdu_durable_indices.update(storage_indices)
        storage_before = storage_usage()
        if cleanup_needed(storage_before):
            for identifier in durable_received:
                if delete_sms(identifier):
                    released.append(identifier)
                else:
                    delete_errors += 1
            for storage_index in sorted(pdu_durable_indices):
                if delete_sim_index(storage_index):
                    pdu_released.append(storage_index)
                else:
                    pdu_delete_errors += 1
        storage_after = storage_usage() if released or pdu_released else storage_before
        result = {
            "ok": errors == 0 and delete_errors == 0 and pdu_delete_errors == 0,
            "scanned": len(ids),
            "imported": imported,
            "inbox_scanned": len(inbox_messages),
            "inbox_imported": inbox_imported,
            "deleted": released,
            "errors": errors,
            "delete_errors": delete_errors,
            "pdu_groups": pdu_complete + pdu_incomplete,
            "pdu_complete": pdu_complete,
            "pdu_incomplete": pdu_incomplete,
            "pdu_imported": pdu_imported,
            "pdu_deleted": pdu_released,
            "pdu_errors": pdu_parse_errors,
            "pdu_delete_errors": pdu_delete_errors,
            "storage_before": storage_before,
            "storage_after": storage_after,
            "last_scan": int(time.time()),
        }
        atomic_text(STATUS, json.dumps(result, ensure_ascii=False) + "\n")
        return result
    finally:
        pool_unlock()


def serve() -> int:
    while True:
        try:
            result = sync_once()
            if result["imported"] or not result["ok"]:
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as error:
            result = {
                "ok": False,
                "error": type(error).__name__,
                "last_scan": int(time.time()),
            }
            try:
                atomic_text(STATUS, json.dumps(result, ensure_ascii=False) + "\n")
            except OSError:
                pass
            print(json.dumps(result, ensure_ascii=False), file=sys.stderr, flush=True)
        time.sleep(INTERVAL)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status:
        try:
            sys.stdout.write(STATUS.read_text(encoding="utf-8"))
            return 0
        except OSError:
            print('{"ok":false,"error":"status_unavailable"}')
            return 1
    if args.once:
        try:
            print(json.dumps(sync_once(), ensure_ascii=False))
            return 0
        except Exception as error:
            print(json.dumps({"ok": False, "error": type(error).__name__}, ensure_ascii=False))
            return 1
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
