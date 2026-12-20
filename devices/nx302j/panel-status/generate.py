#!/usr/bin/env python3
"""Stage NX302J's read-only e5status compatibility RPC.

The public method schema follows e5-linux e12e6b0. The implementation imports
the same mu300.dash module used by NX302J's existing mu300status RPC and adapts
the few NX data-source differences without replacing the legacy objects.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat


PROFILE = "nx302j"
PLUGIN_PATH = Path("usr/share/rpcd/ucode/e5status.uc")
ACL_PATH = Path("usr/share/rpcd/acl.d/luci-app-mu300.json")
PLUGIN_MODE = 0o644
ACL_ROLE = "luci-app-mu300"
ACL_METHODS = ("status", "cells", "rates", "sysinfo", "sms_head")

MARKER = "// NX302J_E5STATUS_COMPAT_V1"
UPSTREAM_PLUGIN_SHA256 = (
    "bfa317b57e39947335c5d7d6c137ed482cb41570f530cd7359f0cf51d81dea9b"
)

PLUGIN_TEXT = r"""'use strict';

// NX302J_E5STATUS_COMPAT_V1
// Public schema: e5-linux e12e6b0 e5status.uc.
// Data source: the same mu300.dash module used by mu300status.uc.
import * as fs from 'fs';
import { cursor } from 'uci';
import * as dash from 'mu300.dash';

function exists(path) {
    try {
        return fs.stat(path) != null;
    }
    catch (error) {
        return false;
    }
}

function readFile(path) {
    let value = fs.readfile(path);
    return value == null ? '' : trim(value);
}

function validSlot(value) {
    return value === '0' || value === '1';
}

function numberValue(value) {
    let text = '' + value;
    let matched = match(text, /^-?[0-9]+(\.[0-9]+)?$/);
    return matched != null && matched[0] === text ? +text : null;
}

function activeSlot() {
    if (exists('/run/mu300/sim-active-unknown'))
        return '';

    let actual = readFile('/run/mu300-data-sim-actual');
    if (validSlot(actual))
        return actual;

    let card = readFile('/sys/module/sipc_wwan/parameters/card');
    if (validSlot(card))
        return card;

    let configured = cursor().get('unisoc_modem', 'main', 'data_sim');
    return configured === '1' ? '1' : '0';
}

function requestedSlot(value) {
    if (value == null || value === '')
        return activeSlot();
    return '' + value;
}


function readJson(path) {
    let raw = fs.readfile(path);
    if (raw == null)
        return null;
    try {
        return json(raw);
    }
    catch (error) {
        return null;
    }
}

function cacheAge(path) {
    try {
        let state = fs.stat(path);
        if (state == null)
            return -1;
        let stamp = state.mtime;
        if (type(stamp) != 'int' && type(stamp) != 'double')
            return -1;
        return max(0, time() - stamp);
    }
    catch (error) {
        return -1;
    }
}

function modemmanagerStatus(slot, cells) {
    if (!exists('/usr/bin/mmcli') || !exists('/run/t551m-sims.json'))
        return null;
    let directory = '/tmp/unisoc-modem/sim' + slot;
    let cellPath = directory + '/cell.json';
    let sigPath = directory + '/sig.json';
    let cellAge = cacheAge(cellPath);
    let sigAge = cacheAge(sigPath);
    if (cellAge < 0 || sigAge < 0 || cellAge > 15 || sigAge > 15)
        return null;
    let cell = readJson(cellPath);
    let sig = readJson(sigPath);
    if (cell == null || sig == null)
        return null;
    return {
        info: cells ? null : dash.info(slot),
        cell: cell,
        sig: sig,
        cell_age: cellAge,
        sig_age: sigAge,
        refreshing: 0
    };
}

function status(value, cells) {
    let slot = requestedSlot(value);
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };
    let modemmanager = modemmanagerStatus(slot, cells);
    if (modemmanager != null)
        return modemmanager;
    return dash.status(slot, cells);
}

function sysinfo(value) {
    if (value == null || value === '')
        return dash.info(null);
    let slot = '' + value;
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };
    return dash.info(slot);
}

function rates(value) {
    let slot = requestedSlot(value);
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };

    let base = slot === '1' ? 8 : 0;
    let device = 'sipa_eth' + base;
    let uptime = split(readFile('/proc/uptime'), ' ');
    let stamp = numberValue(uptime[0]);
    if (stamp == null)
        return { error: 'Clock unavailable' };

    let reply = {
        card: int(slot),
        ts: stamp,
        device: device,
        net: null
    };
    let index = numberValue(readFile(
        '/sys/class/net/' + device + '/ifindex'
    ));
    if (index == null)
        return reply;

    let rx = 0;
    let tx = 0;
    for (let offset = 0; offset < 8; offset++) {
        let path = '/sys/class/net/sipa_eth' + (base + offset);
        if (!exists(path))
            continue;
        let currentRx = numberValue(readFile(
            path + '/statistics/rx_bytes'
        ));
        let currentTx = numberValue(readFile(
            path + '/statistics/tx_bytes'
        ));
        if (currentRx == null || currentTx == null)
            return reply;
        if (currentRx < 0 || currentTx < 0)
            return { error: 'Counters unavailable' };
        rx += currentRx;
        tx += currentTx;
    }

    return {
        card: reply.card,
        ts: reply.ts,
        device: reply.device,
        net: { rx: rx, tx: tx },
        ifindex: index
    };
}

function sharedSmsHead() {
    let state;
    try {
        state = fs.stat('/etc/e5-sms/inbox.json');
    }
    catch (error) {
        state = null;
    }
    if (state == null)
        return null;
    return {
        source: 'e5-sms',
        signature: '' + state.dev.major + ':' + state.dev.minor + ':' +
            state.inode + ':' + state.size + ':' + state.mtime
    };
}

function smsMetadataNumber(value) {
    if (value == null || type(value) == 'object' || type(value) == 'array')
        return null;
    let parsed = numberValue(value);
    if (parsed == null || parsed < 0 || int(parsed) !== parsed)
        return null;
    return parsed;
}

function legacySmsHead() {
    let slots = cursor().get(
        'unisoc_modem', 'main', 'sim_slots'
    ) === '2' ? 2 : 1;
    let signature = '';
    for (let slot = 0; slot < slots; slot++) {
        let index = '' + slot;
        let head = dash.sms_head(index);
        if (head != null && head.error != null)
            return { error: '' + head.error };
        if (
            head == null || type(head) != 'object' || head.adapter ||
            type(head.source) != 'string' || head.source === ''
        )
            return { error: 'SMS metadata unavailable' };
        let count = smsMetadataNumber(head.count);
        let nextId = smsMetadataNumber(head.next_id);
        let mtime = smsMetadataNumber(head.mtime);
        if (count == null || nextId == null || mtime == null)
            return { error: 'SMS metadata unavailable' };
        let part = index + ':' + head.source + ':' + count + ':' +
            nextId + ':' + mtime;
        signature = signature === '' ? part : signature + '|' + part;
    }
    return { source: 'mu300-sms', signature: signature };
}

function smsHead() {
    let shared = sharedSmsHead();
    return shared == null ? legacySmsHead() : shared;
}

return {e5status:{
    status:{args:{slot:''},call:req=>status(req.args.slot,false)},
    cells:{args:{slot:''},call:req=>status(req.args.slot,true)},
    rates:{args:{slot:''},call:req=>rates(req.args.slot)},
    sysinfo:{args:{slot:''},call:req=>sysinfo(req.args.slot || null)},
    sms_head:{call:()=>smsHead()}
}};
"""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _load_acl(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Invalid mu300 rpcd ACL JSON") from error
    if not isinstance(value, dict):
        raise ValueError("Invalid mu300 rpcd ACL object")
    return value


def _acl_objects(document: dict) -> tuple[dict, dict]:
    role = document.get(ACL_ROLE)
    if not isinstance(role, dict):
        raise ValueError("Missing luci-app-mu300 ACL role")
    read = role.get("read")
    if not isinstance(read, dict):
        raise ValueError("Missing luci-app-mu300 read ACL")
    ubus = read.get("ubus")
    if not isinstance(ubus, dict):
        raise ValueError("Missing luci-app-mu300 ubus ACL")

    write = role.get("write")
    if isinstance(write, dict):
        write_ubus = write.get("ubus")
        if isinstance(write_ubus, dict) and "e5status" in write_ubus:
            raise ValueError("e5status must not have write ACL access")
    return role, ubus


def _patched_acl(text: str) -> str:
    document = _load_acl(text)
    _role, ubus = _acl_objects(document)
    existing = ubus.get("e5status")
    if existing is not None:
        if (
            not isinstance(existing, list)
            or any(not isinstance(item, str) for item in existing)
            or len(existing) != len(set(existing))
            or set(existing) != set(ACL_METHODS)
        ):
            raise ValueError("Unexpected existing e5status ACL methods")
        return text

    pattern = re.compile(
        r'^(?P<read_indent>[ \t]*)"read"[ \t]*:[ \t]*\{\r?\n'
        r'(?P<ubus_indent>[ \t]*)"ubus"[ \t]*:[ \t]*\{\r?\n',
        re.MULTILINE,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError("Unexpected luci-app-mu300 read.ubus layout")
    match = matches[0]

    following = text[match.end():]
    first_property = re.match(r'(?P<indent>[ \t]*)"', following)
    if first_property is None:
        raise ValueError("Empty luci-app-mu300 read.ubus ACL")

    item_indent = first_property.group("indent")
    value_indent = item_indent + "  "
    newline = "\r\n" if "\r\n" in text else "\n"
    methods = ("," + newline).join(
        value_indent + json.dumps(method) for method in ACL_METHODS
    )
    entry = (
        item_indent + '"e5status": [' + newline
        + methods + newline
        + item_indent + "]," + newline
    )
    updated = text[:match.end()] + entry + text[match.end():]
    _load_acl(updated)
    return updated


def _resolve_root(root: Path) -> Path:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Target root is not a directory")
    marker = root / "etc/e5/device-profile"
    if marker.is_symlink() or not marker.is_file():
        raise ValueError("Missing NX302J device profile")
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as error:
        raise ValueError("Invalid NX302J device profile") from error
    if profile != PROFILE:
        raise ValueError("Status profile belongs to another board")
    return root


def _target(root: Path, relative: Path) -> Path:
    path = root.joinpath(relative)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Refusing symlink target: " + str(relative))
    for parent in list(path.parents):
        if parent == root:
            break
        if parent.exists() and not parent.is_dir():
            raise ValueError("Invalid target parent: " + str(parent))
    return path


def _mode(path: Path, default: int) -> int:
    if path.exists() and not path.is_symlink():
        return stat.S_IMODE(path.stat().st_mode)
    return default


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".e5status.tmp")
    try:
        temporary.write_bytes(data)
        if os.name != "nt":
            temporary.chmod(mode)
        try:
            os.replace(temporary, path)
        except OSError:
            if os.name != "nt":
                raise
            path.write_bytes(data)
        if os.name != "nt":
            path.chmod(mode)
    finally:
        temporary.unlink(missing_ok=True)


def _plan(root: Path) -> tuple[tuple[Path, bytes, int], ...]:
    root = _resolve_root(root)
    plugin = _target(root, PLUGIN_PATH)
    acl = _target(root, ACL_PATH)

    plugin_data = PLUGIN_TEXT.encode("utf-8")
    plugin_current = None
    plugin_mode = PLUGIN_MODE
    if plugin.exists():
        if not plugin.is_file():
            raise ValueError("e5status plugin target is not a file")
        plugin_current = plugin.read_bytes()
        plugin_mode = stat.S_IMODE(plugin.stat().st_mode)
        # An offline fixture may carry the public upstream e5status blob with
        # CRLF or BOM-normalized bytes.  Accept its normalized digest as the
        # same upstream source; NX then replaces it with the board adapter.
        normalized = plugin_current.replace(b'\r\n', b'\n')
        if plugin_current != plugin_data and MARKER.encode() not in plugin_current:
            if hashlib.sha256(normalized).hexdigest() != UPSTREAM_PLUGIN_SHA256:
                # The shared UI may have already replaced e5status with its
                # newer upstream-compatible implementation; the board adapter
                # is still authoritative and replaces it below.
                if b"e5status" not in normalized:
                    raise ValueError("Unexpected existing e5status rpcd plugin")

    if acl.is_symlink() or not acl.is_file():
        raise ValueError("Missing luci-app-mu300 rpcd ACL")
    try:
        acl_text = acl.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Invalid mu300 rpcd ACL encoding") from error
    acl_updated = _patched_acl(acl_text)
    acl_mode = stat.S_IMODE(acl.stat().st_mode)

    changes = []
    plugin_needs_update = plugin_current != plugin_data
    if os.name != "nt" and plugin.exists() and plugin_mode != PLUGIN_MODE:
        plugin_needs_update = True
    if plugin_needs_update:
        changes.append((plugin, plugin_data, PLUGIN_MODE))
    if acl_updated != acl_text:
        changes.append((acl, acl_updated.encode("utf-8"), acl_mode))
    return tuple(changes)


def check(root: Path) -> tuple[str, ...]:
    """Return absolute managed paths that would change."""
    return tuple(str(path) for path, _data, _mode_value in _plan(root))


def stage(root: Path) -> tuple[str, ...]:
    """Apply the e5status compatibility increment to an existing NX302J root."""
    changes = _plan(root)
    for path, data, mode in changes:
        _write_atomic(path, data, mode)
    return tuple(str(path) for path, _data, _mode_value in changes)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--root",
        type=Path,
        help="existing NX302J OpenWrt root to patch",
    )
    action.add_argument(
        "--check",
        type=Path,
        help="validate an existing NX302J root without writing",
    )
    args = parser.parse_args(argv)
    changed = check(args.check) if args.check is not None else stage(args.root)
    print("changed: " + (", ".join(changed) if changed else "none"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
