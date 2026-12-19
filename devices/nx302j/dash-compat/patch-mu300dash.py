#!/usr/bin/env python3
"""Patch an existing mu300-linux mu300dash for the NX302J compatibility layer.

The input is the real mu300-linux implementation that uses mu300-sms and the
per-request sim-scope helper.  The e5-linux/changxing60 implementation backs
SMS with t551m-sms instead and is deliberately rejected as a different backend.

The generator accepts the original mu300-linux source and the previously
deployed V1 compatibility source.  It emits one idempotent V2 increment:

* Standard ``sim_set`` and ``sim_status`` methods with the upstream argument
  schema.  Requests are strictly validated before the legacy backend is
  entered: slot/current must be the JSON strings ``"0"`` or ``"1"`` and
  confirm must be the JSON boolean ``true``.
* ``sim_set`` reads ``$DASH/data-sim get`` first.  It refuses a stale current
  card, returns the upstream no-op shape only when actual and saved cards
  already match, and otherwise submits to the real legacy
  ``$DASH/data-sim start`` job queue.  A backend failure is never rewritten as
  completion.
* Legacy data-sim task IDs are ten characters.  ``sim_set`` exposes an
  invertible 32-character lowercase hexadecimal token so upstream Changxing
  60 callers, which validate ``^[a-f0-9]{32}$``, can poll ``sim_status``.
  ``sim_status`` decodes that token to the real legacy ID before calling
  ``$DASH/data-sim status`` and also accepts an existing ten-character legacy
  ID from older callers.  The backend state, success flag, and error text are
  preserved.  Queued jobs are reported as running, and running is never
  reported as done.
* ``rates`` accepts the upstream ``slot`` argument and reads per-card SIPA
  counters through an embedded ucode program.  ``slot 0`` aggregates
  ``sipa_eth0`` through ``sipa_eth7`` and ``slot 1`` aggregates ``sipa_eth8``
  through ``sipa_eth15``.  An explicit slot never falls back to the other
  card.  The upstream ``card/ts/device/net`` fields coexist with the legacy
  flat ``available/device/ifindex/boot_id/ts/rx/tx`` fields.
* Existing ``data_sim_get/set/status``, ``rates`` consumers, the six-parameter
  ``button_set`` declaration and dispatch, Wi-Fi sleep, SMS, and all other
  legacy methods remain in place.

* wifi_sleep_get and wifi_sleep_set, forwarded verbatim to the upstream
  ``$DASH/wifi-sleep`` ucode entry point.  The current mu300-linux script
  already has these two methods; older mu300-linux copies receive them.
* ``sms_send.card`` (the upstream field) mapped to the existing per-request
  ``slot`` scope.  Explicit card and slot values must agree.
* ``card`` and ``sim`` on sms_list message objects, derived from the pool that
  was actually read.  The root pool is SIM1/card 0 and its ``sim1`` subtree is
  SIM2/card 1.  No cross-pool aggregation is invented.
  The network data-SIM setting does not relabel the root pool: callers that
  need SIM2/card 1 for sms_list must pass an explicit slot.
* Strict validation of explicit slot/card values.  Invalid values, a card on
  methods that have no verified card mapping, and slot 1 on a single-SIM
  system are rejected before the SMS backend or AT layer is entered.
* ``sms_delete.sim`` remains the existing delete-from-SIM-storage switch.  It
  is not a card selector and is never aliased to ``slot``.

All legacy sms_* calls that use ``slot`` remain on the existing code path.
The patch never probes a modem, reads a serial device, or invokes an AT tool.

Target runtime dependencies (provided by the existing image, not by this
script):

* /bin/sh, cat, command, date, grep, jsonfilter, kill, mkdir, mv, printf, rm,
  rmdir, sed, setsid, tail, timeout, tr, awk, and uci, provided by the existing
  BusyBox/POSIX runtime;
* /usr/bin/ucode with the built-in fs module and the uci module, for JSON
  validation, legacy job-ID translation, and per-slot rate aggregation;
* ``$DASH/wifi-sleep`` plus its wifi-sleep.uc and wifi-sleep-input.uc
  companions, ubus/uloop/uci modules and the unisoc-wifi-sleep service for the
  two Wi-Fi methods;
* ``$DASH/data-sim``, ``$DASH/lock-jobs.sh``, and the existing
  /opt/mu300/bin/mu300-data-sim adapter for the standard SIM methods.  The
  adapter keeps its existing AT, netifd, SIM-radio, and UCI ownership.  This
  patch creates no second AT owner and performs no modem access while merely
  listing or validating requests;
* ``$DASH/sim-scope.sh`` for per-request SIM scoping;
* ``/opt/mu300/lib/sms-pool.sh`` (or MU300_SMS_POOL_LIB), mu300-sms (or the
  configured unisoc_modem.main.sms_command), and the existing mu300-smsd.
  The default mu300-sms backend also uses mu300-at and the single mu300-atd
  channel owner.  This patch creates no AT owner.

Only Python's standard library is needed to run this patch generator.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


MARKER_V1 = '# NX302J_MU300DASH_COMPAT_V1'
MARKER = '# NX302J_MU300DASH_COMPAT_V2'
KNOWN_MU300_LINUX_SHA256 = (
    'a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c'
)

RUNTIME_DEPENDENCIES = (
    {
        'component': 'shell',
        'provides': '/bin/sh, cat, command, date, grep, jsonfilter, kill, mkdir, mv, printf, rm, rmdir, sed, setsid, tail, timeout, tr, awk, uci',
        'reason': 'existing mu300dash and validation helpers',
    },
    {
        'component': 'ucode',
        'provides': '/usr/bin/ucode with fs and uci modules; $DASH/wifi-sleep (+ wifi-sleep.uc, wifi-sleep-input.uc)',
        'reason': 'standard SIM JSON validation, legacy job translation, per-slot rates, and Wi-Fi sleep forwarding; ubus/uloop/uci modules and the unisoc-wifi-sleep service remain required for live Wi-Fi sleep operation',
    },
    {
        'component': 'data-sim',
        'provides': '$DASH/data-sim, $DASH/lock-jobs.sh, and /opt/mu300/bin/mu300-data-sim with its existing AT/netifd dependencies',
        'reason': 'real legacy data-SIM get/start/status backend used by data_sim_* and by the standard sim_set/sim_status adapter; no second AT owner is created',
    },
    {
        'component': 'sim-scope',
        'provides': '$DASH/sim-scope.sh',
        'reason': 'existing per-request MU300_SIM_SLOT isolation for explicit slot/card requests',
    },
    {
        'component': 'sms',
        'provides': '/opt/mu300/lib/sms-pool.sh, mu300-sms (or configured sms_command), mu300-smsd; default backend also requires mu300-at and the existing mu300-atd',
        'reason': 'existing SMS storage and send/sync backend; the patch creates no AT owner',
    },
)

OLD_RATES_EARLY = """# The 1 s counter lane needs neither SMS configuration nor forensic logging.
if [ "${1:-}" = call ] && [ "${2:-}" = rates ]; then
    exec "$DASH/dashboard-rates"
fi
"""

OLD_RATES_DISPATCH = '        rates)      "$DASH/dashboard-rates" ;;\n'
NEW_RATES_DISPATCH = '        rates)      m_nx_rates ;;\n'

SIM_GET_DECL = '\t"sim_get": { },\n'
V2_SIM_DECLS = (
    '\t"sim_set": { "slot": "String", "current": "String", "confirm": false },\n'
    '\t"sim_status": { "id": "String" },\n'
)
OLD_RATES_DECL = '\t"rates": { },\n'
NEW_RATES_DECL = '\t"rates": { "slot": "String" },\n'
BUTTON_SET_DECL = (
    '\t"button_set": { "long": "String", "long_command": "String", '
    '"double": "String", "double_command": "String", '
    '"power_double": "String", "power_double_command": "String" },\n'
)
DATA_SIM_GET_DECL = '\t"data_sim_get": { },\n'
DATA_SIM_SET_DECL = '\t"data_sim_set": { "target": "String" },\n'
DATA_SIM_STATUS_DECL = '\t"data_sim_status": { "id": "String" },\n'

SMS_POOL_ANCHOR = (
    '. "${MU300_SMS_POOL_LIB:-/opt/mu300/lib/sms-pool.sh}" || exit 1\n'
)

RATES_UCODE = r'''import * as fs from "fs";
import { cursor } from "uci";

function whole(s, re) {
    let m = match(s, re);
    return m && m[0] === "" + s ? m : null;
}
function readText(path) {
    try {
        let value = fs.readfile(path);
        return value == null ? "" : trim(value);
    } catch (e) {
        return "";
    }
}
function exists(path) {
    try {
        return fs.stat(path) != null;
    } catch (e) {
        return false;
    }
}
function num(value) {
    if (value == null)
        return null;
    let text = "" + value;
    return whole(text, /^-?[0-9]+(\.[0-9]+)?$/) ? +text : null;
}
function activeSlot() {
    if (exists("/run/mu300/sim-active-unknown"))
        return "";
    let actual = readText("/run/mu300-data-sim-actual");
    if (actual === "0" || actual === "1")
        return actual;
    let card = readText("/sys/module/sipc_wwan/parameters/card");
    if (card === "0" || card === "1")
        return card;
    let configured = "";
    try {
        configured = cursor().get("unisoc_modem", "main", "data_sim") || "";
    } catch (e) {
        configured = "";
    }
    return configured === "1" ? "1" : "0";
}
function out(value) {
    print(sprintf("%J\n", value));
    exit(0);
}
function fail(message) {
    out({ error: message });
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let input = {};
if (raw != null && trim(raw) != "") {
    try {
        input = json(raw);
    } catch (e) {
        fail("Invalid SIM slot");
    }
}
if (type(input) != "object")
    fail("Invalid SIM slot");
let requested = input.slot;
let slot = "";
if (requested == null || requested === "") {
    slot = activeSlot();
} else if (type(requested) == "string" &&
           (requested === "0" || requested === "1")) {
    slot = requested;
} else {
    fail("Invalid SIM slot");
}
if (slot !== "0" && slot !== "1")
    fail("Invalid SIM slot");
let uptime = readText("/proc/uptime");
let clock = uptime === "" ? null : num(split(uptime, " ")[0]);
if (clock == null)
    fail("Clock unavailable");
let base = slot === "1" ? 8 : 0;
let device = "sipa_eth" + base;
let boot = readText("/proc/sys/kernel/random/boot_id");
let reply = {
    card: int(slot),
    ts: clock,
    device: device,
    net: null,
    available: false,
    ifindex: null,
    boot_id: boot,
    rx: null,
    tx: null
};
let indexValue = num(readText("/sys/class/net/" + device + "/ifindex"));
if (indexValue == null)
    out(reply);
let rx = 0;
let tx = 0;
for (let offset = 0; offset < 8; offset++) {
    let path = "/sys/class/net/sipa_eth" + (base + offset);
    if (!exists(path))
        continue;
    let currentRx = num(readText(path + "/statistics/rx_bytes"));
    let currentTx = num(readText(path + "/statistics/tx_bytes"));
    if (currentRx == null || currentTx == null)
        out(reply);
    if (currentRx < 0 || currentTx < 0)
        fail("Counters unavailable");
    rx += currentRx;
    tx += currentTx;
}
reply.available = true;
reply.ifindex = indexValue;
reply.net = { rx: rx, tx: tx };
reply.rx = rx;
reply.tx = tx;
out(reply);
'''

SIM_VALIDATE_UCODE = r'''import * as fs from "fs";

function out(value) {
    print(sprintf("%J\n", value));
}
function fail(message) {
    out({ ok: false, state: "error", error: message });
    exit(1);
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let input = null;
try {
    input = json(raw);
} catch (e) {
    input = null;
}
if (type(input) != "object")
    fail("Invalid SIM switch request");
if (type(input.slot) != "string" ||
    (input.slot !== "0" && input.slot !== "1"))
    fail("Select a valid SIM slot");
if (type(input.current) != "string" ||
    (input.current !== "0" && input.current !== "1"))
    fail("Select a valid SIM slot");
if (input.confirm !== true)
    fail("Confirm the data SIM switch");
print(input.slot + " " + input.current + "\n");
exit(0);
'''

SIM_GET_CHECK_UCODE = r'''import * as fs from "fs";

function whole(s, re) {
    let m = match(s, re);
    return m && m[0] === "" + s ? m : null;
}
function out(value) {
    print(sprintf("%J\n", value));
}
function fail(message) {
    out({ ok: false, state: "error", error: message });
    exit(1);
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let reply = null;
try {
    reply = json(raw);
} catch (e) {
    reply = null;
}
if (type(reply) != "object")
    fail("Cannot read the current data SIM");
if (!(reply.ok === true || reply.ok === 1)) {
    let message = type(reply.error) == "string" && reply.error !== ""
        ? reply.error : "Cannot read the current data SIM";
    fail(message);
}
let actualType = type(reply.actual_sim);
if ((actualType != "int" && actualType != "double") ||
    !whole("" + reply.actual_sim, /^[01]$/))
    fail("Cannot read the current data SIM");
let actual = "" + reply.actual_sim;
if (actual !== getenv("MU300_REQUEST_CURRENT"))
    fail("Data SIM changed; refresh before switching");
let target = getenv("MU300_REQUEST_TARGET");
let savedType = type(reply.saved_sim);
let saved = "";
if ((savedType == "int" || savedType == "double") &&
    whole("" + reply.saved_sim, /^[01]$/))
    saved = "" + reply.saved_sim;
if (actual === target && saved === target && reply.ready === true) {
    print("DONE\n");
    exit(0);
}
print("SUBMIT\n");
exit(0);
'''

SIM_START_UCODE = r'''import * as fs from "fs";

const ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
const HEX = "0123456789abcdef";
function whole(s, re) {
    let m = match(s, re);
    return m && m[0] === "" + s ? m : null;
}
function out(value) {
    print(sprintf("%J\n", value));
}
function fail(message) {
    out({ ok: false, state: "error", error: message });
    exit(0);
}
function encodeLegacy(value) {
    if (type(value) != "string" ||
        !whole(value, /^[A-Za-z0-9]{10}$/))
        return null;
    let encoded = "";
    for (let i = 0; i < 10; i++) {
        let pos = index(ALPHABET, substr(value, i, 1));
        if (pos < 0 || pos > 61)
            return null;
        encoded += substr(HEX, int(pos / 16), 1) +
            substr(HEX, pos % 16, 1);
    }
    return encoded + "000000000000";
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let reply = null;
try {
    reply = json(raw);
} catch (e) {
    reply = null;
}
if (type(reply) != "object")
    fail("SIM backend unavailable");
if (!(reply.ok === true || reply.ok === 1)) {
    let message = type(reply.error) == "string" && reply.error !== ""
        ? reply.error : "Data SIM switch failed";
    fail(message);
}
let state = type(reply.state) == "string" ? reply.state : "running";
if (state === "queued")
    state = "running";
if (state === "done") {
    let done = {
        ok: true,
        state: "done",
        target: getenv("MU300_REQUEST_TARGET")
    };
    if (reply.unchanged === true)
        done.unchanged = true;
    out(done);
    exit(0);
}
if (state !== "running")
    fail("Invalid SIM switch response");
let token = encodeLegacy(reply.id);
if (token == null)
    fail("Invalid SIM switch job");
out({
    ok: true,
    state: "running",
    id: token,
    target: getenv("MU300_REQUEST_TARGET")
});
exit(0);
'''

SIM_STATUS_ID_UCODE = r'''import * as fs from "fs";

const ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
const HEX = "0123456789abcdef";
function whole(s, re) {
    let m = match(s, re);
    return m && m[0] === "" + s ? m : null;
}
function out(value) {
    print(sprintf("%J\n", value));
}
function fail(message) {
    out({ ok: false, state: "error", error: message });
    exit(1);
}
function decodeToken(value) {
    if (type(value) != "string" ||
        !whole(value, /^[a-f0-9]{32}$/))
        return null;
    if (substr(value, 20) !== "000000000000")
        return null;
    let legacy = "";
    for (let i = 0; i < 20; i += 2) {
        let pos = int(substr(value, i, 2), 16);
        if (pos < 0 || pos > 61)
            return null;
        legacy += substr(ALPHABET, pos, 1);
    }
    return legacy;
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let input = null;
try {
    input = json(raw);
} catch (e) {
    input = null;
}
if (type(input) != "object" || type(input.id) != "string")
    fail("Invalid SIM switch job");
let publicId = input.id;
let legacy = null;
if (whole(publicId, /^[A-Za-z0-9]{10}$/))
    legacy = publicId;
else
    legacy = decodeToken(publicId);
if (legacy == null)
    fail("Invalid SIM switch job");
print(legacy + " " + publicId + "\n");
exit(0);
'''

SIM_STATUS_UCODE = r'''import * as fs from "fs";

function out(value) {
    print(sprintf("%J\n", value));
}
function fail(message) {
    out({ ok: false, state: "error", error: message });
    exit(1);
}

let raw = null;
try {
    raw = fs.readfile("/dev/stdin");
} catch (e) {
    raw = null;
}
let reply = null;
try {
    reply = json(raw);
} catch (e) {
    reply = null;
}
if (type(reply) != "object" || type(reply.state) != "string")
    fail("Unable to read SIM switch status");
let state = reply.state;
if (state === "queued")
    state = "running";
if (state !== "running" && state !== "done" && state !== "error")
    fail("Unable to read SIM switch status");
let legacy = getenv("MU300_LEGACY_ID");
let publicId = getenv("MU300_PUBLIC_ID");
if (type(reply.id) == "string" && reply.id !== legacy)
    fail("Invalid SIM switch job");
let ok = reply.ok === true || reply.ok === 1;
let result = { ok: ok, state: state };
if (type(reply.id) == "string")
    result.id = publicId;
if (type(reply.error) == "string")
    result.error = reply.error;
else if (reply.error === null)
    result.error = null;
if (state === "error" && type(result.error) != "string")
    result.error = "SIM switch failed";
out(result);
exit(0);
'''


def _ucode_arg(source: str) -> str:
    if "'" in source:
        raise ValueError('embedded ucode must not contain a single quote')
    return "'" + source + "'"


V2_STANDARD_BLOCK = (
    "# NX302J_MU300DASH_COMPAT_V2: standard SIM RPC names and per-slot rates.\n"
    "m_nx_rates() {\n"
    "    local nx_result\n"
    '    nx_result=$(printf \'%s\' "$INPUT" | ucode -e '
    + _ucode_arg(RATES_UCODE)
    + " 2>/dev/null)\n"
    "    if [ -n \"$nx_result\" ]; then\n"
    "        printf '%s\\n' \"$nx_result\"\n"
    "    else\n"
    "        printf '{\"error\":\"Counters unavailable\"}\\n'\n"
    "    fi\n"
    "    exit 0\n"
    "}\n"
    "m_nx_sim_set() {\n"
    "    local nx_validated nx_target nx_current nx_get nx_decision nx_start nx_result\n"
    '    nx_validated=$(printf \'%s\' "$INPUT" | ucode -e '
    + _ucode_arg(SIM_VALIDATE_UCODE)
    + " 2>/dev/null)\n"
    "    case \"$nx_validated\" in\n"
    "        '0 0'|'0 1'|'1 0'|'1 1') ;;\n"
    "        *'{'*) printf '%s\\n' \"$nx_validated\"; exit 0 ;;\n"
    "        *) printf '{\"ok\":false,\"state\":\"error\",\"error\":\"Invalid SIM switch request\"}\\n'; exit 0 ;;\n"
    "    esac\n"
    "    set -- $nx_validated\n"
    "    nx_target=${1:-}\n"
    "    nx_current=${2:-}\n"
    "    nx_get=$(\"$DASH/data-sim\" get 2>/dev/null)\n"
    "    nx_decision=$(printf '%s' \"$nx_get\" | "
    "MU300_REQUEST_TARGET=\"$nx_target\" MU300_REQUEST_CURRENT=\"$nx_current\" "
    "ucode -e "
    + _ucode_arg(SIM_GET_CHECK_UCODE)
    + " 2>/dev/null)\n"
    "    case \"$nx_decision\" in\n"
    "        DONE)\n"
    "            printf '{\"ok\":true,\"state\":\"done\",\"target\":\"%s\",\"unchanged\":true}\\n' \"$nx_target\"\n"
    "            exit 0 ;;\n"
    "        SUBMIT) ;;\n"
    "        *'{'*) printf '%s\\n' \"$nx_decision\"; exit 0 ;;\n"
    "        *) printf '{\"ok\":false,\"state\":\"error\",\"error\":\"Cannot read the current data SIM\"}\\n'; exit 0 ;;\n"
    "    esac\n"
    "    nx_start=$(\"$DASH/data-sim\" start \"$nx_target\" 2>/dev/null)\n"
    "    nx_result=$(printf '%s' \"$nx_start\" | "
    "MU300_REQUEST_TARGET=\"$nx_target\" ucode -e "
    + _ucode_arg(SIM_START_UCODE)
    + " 2>/dev/null)\n"
    "    if [ -n \"$nx_result\" ]; then\n"
    "        printf '%s\\n' \"$nx_result\"\n"
    "    else\n"
    "        printf '{\"ok\":false,\"state\":\"error\",\"error\":\"SIM backend unavailable\"}\\n'\n"
    "    fi\n"
    "    exit 0\n"
    "}\n"
    "m_nx_sim_status() {\n"
    "    local nx_validated nx_legacy nx_public nx_status nx_result\n"
    '    nx_validated=$(printf \'%s\' "$INPUT" | ucode -e '
    + _ucode_arg(SIM_STATUS_ID_UCODE)
    + " 2>/dev/null)\n"
    "    case \"$nx_validated\" in\n"
    "        *'{'*) printf '%s\\n' \"$nx_validated\"; exit 0 ;;\n"
    "    esac\n"
    "    set -- $nx_validated\n"
    "    nx_legacy=${1:-}\n"
    "    nx_public=${2:-}\n"
    "    if [ \"$#\" -ne 2 ] || [ -z \"$nx_legacy\" ] || [ -z \"$nx_public\" ]; then\n"
    "        printf '{\"ok\":false,\"state\":\"error\",\"error\":\"Invalid SIM switch job\"}\\n'\n"
    "        exit 0\n"
    "    fi\n"
    "    nx_status=$(\"$DASH/data-sim\" status \"$nx_legacy\" 2>/dev/null)\n"
    "    nx_result=$(printf '%s' \"$nx_status\" | "
    "MU300_LEGACY_ID=\"$nx_legacy\" MU300_PUBLIC_ID=\"$nx_public\" ucode -e "
    + _ucode_arg(SIM_STATUS_UCODE)
    + " 2>/dev/null)\n"
    "    if [ -n \"$nx_result\" ]; then\n"
    "        printf '%s\\n' \"$nx_result\"\n"
    "    else\n"
    "        printf '{\"ok\":false,\"state\":\"error\",\"error\":\"Unable to read SIM switch status\"}\\n'\n"
    "    fi\n"
    "    exit 0\n"
    "}\n"
    "case \"${1:-}:${2:-}\" in\n"
    "    call:rates) m_nx_rates ;;\n"
    "    call:sim_set) m_nx_sim_set ;;\n"
    "    call:sim_status) m_nx_sim_status ;;\n"
    "esac"
)

OLD_SCOPE_BLOCK = """case "${1:-}:${2:-}" in
call:status|call:cells|call:signal|call:at|call:at_history|call:lock_get|call:lock_set|call:lock_status|call:act|call:sms_*|call:traffic_*)
    requested_slot=$(printf '%s' "$INPUT" | jsonfilter -e '@.slot' 2>/dev/null)
    if [ -n "$requested_slot" ]; then
        . "$DASH/sim-scope.sh"
        sim_scope "$requested_slot" || { printf '{"ok":0,"error":"SIM 卡槽不可用"}\\n'; exit 1; }
    fi
    ;;
esac"""

NEW_SCOPE_BLOCK = """# NX302J_MU300DASH_COMPAT_V1: upstream-compatible slots and Wi-Fi methods;
# validation uses JSON and UCI only and never opens or queues on the AT layer.
case "${1:-}:${2:-}" in
call:status|call:cells|call:signal|call:at|call:at_history|call:lock_get|call:lock_set|call:lock_status|call:act|call:sms_*|call:traffic_*)
    requested_slot=$(printf '%s' "$INPUT" | jsonfilter -e '@.slot' 2>/dev/null)
    requested_card=
    case "${requested_slot:-}" in
        ''|null) requested_slot= ;;
        0|1) ;;
        *) printf '{"ok":0,"error":"SIM 卡槽不可用"}\\n'; exit 0 ;;
    esac
    if [ "${1:-}" = call ] && [ "${2:-}" = sms_send ]; then
        requested_card=$(printf '%s' "$INPUT" | jsonfilter -e '@.card' 2>/dev/null)
        case "${requested_card:-}" in
            ''|null) requested_card= ;;
            0|1) ;;
            *) printf '{"ok":0,"error":"Invalid SIM card"}\\n'; exit 0 ;;
        esac
        if [ -n "$requested_card" ]; then
            if [ -n "$requested_slot" ] && [ "$requested_slot" != "$requested_card" ]; then
                printf '{"ok":0,"error":"Conflicting SIM slot and card"}\\n'; exit 0
            fi
            requested_slot=$requested_card
        fi
    elif [ "${1:-}" = call ]; then
        case "${2:-}" in
            sms_*)
                requested_card=$(printf '%s' "$INPUT" | jsonfilter -e '@.card' 2>/dev/null)
                case "${requested_card:-}" in
                    ''|null) ;;
                    *) printf '{"ok":0,"error":"Invalid SIM card"}\\n'; exit 0 ;;
                esac
                ;;
        esac
    fi
    if [ -n "$requested_slot" ]; then
        [ -r "$DASH/sim-scope.sh" ] || { printf '{"ok":0,"error":"Missing SIM scope dependency: sim-scope.sh"}\\n'; exit 0; }
        . "$DASH/sim-scope.sh"
        sim_scope "$requested_slot" || { printf '{"ok":0,"error":"SIM 卡槽不可用"}\\n'; exit 0; }
    fi
    ;;
esac"""

OLD_SMS_LIST_LOCAL = (
    '    local page out sms_store sms_used sms_total sms_seen\n'
)
NEW_SMS_LIST_LOCAL = (
    '    local page out sms_store sms_used sms_total sms_seen sms_card sms_sim\n'
)

OLD_AWK_CALL = (
    '    printf \'%s\\n\' "$out" | awk -v sms_used="$sms_used" -v sms_total="$sms_total" -v sms_seen="$sms_seen" \'\n'
)
NEW_AWK_CALL = (
    '    sms_card=${MU300_SIM_SLOT:-0}\n'
    '    case "$sms_card" in\n'
    '        0) sms_sim=SIM1 ;;\n'
    '        1) sms_sim=SIM2 ;;\n'
    '        *) printf \'{"error":"invalid SMS pool scope"}\\n\'; return ;;\n'
    '    esac\n'
    '    printf \'%s\\n\' "$out" | awk -v sms_used="$sms_used" -v sms_total="$sms_total" -v sms_seen="$sms_seen" -v sms_card="$sms_card" -v sms_sim="$sms_sim" \'\n'
)

OLD_SMS_ROW_PRINTF = (
    '                printf "%s{\\"id\\":%s,\\"status\\":%s,\\"dir\\":%s,\\"peer\\":%s,\\"time\\":%s,\\"preview\\":%s}",\n'
    '                    (n++ ? "," : ""), q(id), q(st), q(dir), q(peer), q(tm), q(prev)\n'
)
NEW_SMS_ROW_PRINTF = (
    '                printf "%s{\\"id\\":%s,\\"status\\":%s,\\"dir\\":%s,\\"peer\\":%s,\\"time\\":%s,\\"preview\\":%s,\\"card\\":%s,\\"sim\\":%s}",\n'
    '                    (n++ ? "," : ""), q(id), q(st), q(dir), q(peer), q(tm), q(prev), sms_card, q(sms_sim)\n'
)

OLD_SMS_SEND_DECL = (
    '\t"sms_send": { "num": "String", "text": "String", "slot": "String" },\n'
)
NEW_SMS_SEND_DECL = (
    '\t"sms_send": { "num": "String", "text": "String", "slot": "String", "card": "String" },\n'
)

TRAFFIC_IMPORT_DECL = (
    '\t"traffic_import": { "slot": "String", "csv": "String", "mode": "String", "confirm": false },\n'
)
WIFI_SLEEP_DECLS = (
    '\t"wifi_sleep_get": { },\n',
    '\t"wifi_sleep_set": { "minutes": "String" },\n',
)

TRAFFIC_DISPATCH_ANCHOR = """            case "$2" in traffic_export) method=export_csv;; *) method=import_csv;; esac
            ubus -t 5 call unisoc.traffic "$method" "$params" 2>/dev/null || printf '{"ok":0,"error":"traffic_unavailable"}\\n'
            ;;
"""

WIFI_SLEEP_DISPATCH = """        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;
        wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp '@.minutes')" ;;
"""

E5_SMS_BACKEND_MARKERS = (
    '"$DASH/t551m-sms" list',
    'echo "{\\"ok\\":0,\\"error\\":\\"no such method\\"}"',
)

MU300_LINUX_MARKERS = (
    'DASH=${MU300_DASH_BIN:-/usr/libexec/unisoc-modem}',
    'export MU300_SMS_POOL=$(mu300_sms_pool adapter)',
    '. "${MU300_SMS_POOL_LIB:-/opt/mu300/lib/sms-pool.sh}" || exit 1',
    'm_sms_list() {',
    'm_sms_send() {',
    'sms-job)',
)


class PatchError(ValueError):
    """Input is not a supported, unambiguous mu300-linux mu300dash."""


@dataclass(frozen=True)
class Inspection:
    input: str
    sha256: str
    normalized_sha256: str
    implementation: str
    state: str
    known_revision: str | None
    compatibility_version: int
    wifi_sleep: str
    sms_card_declaration: str
    sms_list_card_projection: str
    early_rates: str
    standard_sim: str
    rates_slot: str
    rates_dispatch: str
    button_set_six_params: str
    legacy_data_sim: str
    runtime_dependencies: tuple[dict, ...]

    def report(self) -> dict:
        data = asdict(self)
        data['runtime_dependencies'] = list(self.runtime_dependencies)
        return data


def _count(text: str, needle: str, label: str, count: int = 1) -> int:
    actual = text.count(needle)
    if actual != count:
        raise PatchError(
            'unexpected mu300dash layout: expected %d occurrence(s) of %s, found %d'
            % (count, label, actual)
        )
    return actual


def _decode_script(raw: bytes) -> str:
    if not raw or b'\x00' in raw:
        raise PatchError('input is empty or contains NUL bytes')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise PatchError('input is not UTF-8 mu300dash source') from exc
    # OpenWrt executes LF scripts.  Accepting CRLF from a Windows checkout
    # must not make every exact anchor fail; output is always canonical LF.
    return text.replace('\r\n', '\n')


def _implementation(text: str) -> tuple[str, str | None]:
    normalized_hash = hashlib.sha256(text.encode('utf-8')).hexdigest()
    marker_hits = sum(text.count(marker) for marker in MU300_LINUX_MARKERS)
    e5_hits = text.count(E5_SMS_BACKEND_MARKERS[0]) + text.count('t551m-sms')
    if (any(m in text for m in E5_SMS_BACKEND_MARKERS) or e5_hits) and marker_hits < len(MU300_LINUX_MARKERS):
        return 'e5-linux-changxing60', None
    if marker_hits != len(MU300_LINUX_MARKERS):
        missing = [marker for marker in MU300_LINUX_MARKERS if marker not in text]
        raise PatchError(
            'input is not a recognized mu300-linux mu300dash implementation'
            + ('; missing anchors: ' + repr(missing) if missing else '')
        )
    if 't551m-sms' in text:
        raise PatchError('mixed mu300-linux/t551m-sms implementations are not supported')
    revision = None
    if normalized_hash == KNOWN_MU300_LINUX_SHA256:
        revision = 'mu300-linux-981ae59a53cfd1a8b2f9b60502170ec30dcff35f'
    return 'mu300-linux', revision


def _wifi_state(text: str) -> str:
    decl_hits = [text.count(line) for line in WIFI_SLEEP_DECLS]
    dispatch_hits = [
        text.count('        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;\n'),
        text.count(
            '        wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp \'@.minutes\')" ;;\n'
        ),
    ]
    if decl_hits == [1, 1] and dispatch_hits == [1, 1]:
        return 'present'
    if decl_hits == [0, 0] and dispatch_hits == [0, 0]:
        return 'absent'
    raise PatchError(
        'partial or duplicate wifi_sleep_get/set wiring '
        f'(declarations={decl_hits}, dispatch={dispatch_hits})'
    )


def _sms_card_state(text: str) -> tuple[str, str]:
    decl_old = text.count(OLD_SMS_SEND_DECL)
    decl_new = text.count(NEW_SMS_SEND_DECL)
    if decl_new == 1 and decl_old == 0:
        declaration = 'present'
    elif decl_old == 1 and decl_new == 0:
        declaration = 'absent'
    else:
        raise PatchError(
            'unexpected sms_send declaration layout '
            f'(legacy={decl_old}, compatible={decl_new})'
        )

    if text.count(NEW_AWK_CALL) == 1 and text.count(NEW_SMS_ROW_PRINTF) == 1:
        projection = 'present'
    elif text.count(OLD_AWK_CALL) == 1 and text.count(OLD_SMS_ROW_PRINTF) == 1:
        projection = 'absent'
    else:
        raise PatchError('unexpected sms_list projection layout')
    return declaration, projection


def _rates_early_state(text: str) -> str:
    hits = text.count(OLD_RATES_EARLY)
    if hits == 1:
        return 'present'
    if hits == 0:
        return 'absent'
    raise PatchError(
        'duplicate early rates dispatch: expected at most one occurrence, '
        f'found {hits}'
    )


def _standard_sim_state(text: str) -> str:
    block_hits = text.count(''.join(V2_SIM_DECLS))
    method_hits = (
        text.count('\t"sim_set":'),
        text.count('\t"sim_status":'),
    )
    if block_hits == 1 and method_hits == (1, 1):
        return 'present'
    if block_hits == 0 and method_hits == (0, 0):
        return 'absent'
    raise PatchError(
        'partial or duplicate standard SIM declarations '
        f'(block={block_hits}, methods={method_hits})'
    )


def _rates_slot_state(text: str) -> str:
    old_hits = text.count(OLD_RATES_DECL)
    new_hits = text.count(NEW_RATES_DECL)
    if new_hits == 1 and old_hits == 0:
        return 'present'
    if old_hits == 1 and new_hits == 0:
        return 'absent'
    raise PatchError(
        'unexpected rates declaration layout '
        f'(legacy={old_hits}, slotted={new_hits})'
    )


def _rates_dispatch_state(text: str) -> str:
    old_hits = text.count(OLD_RATES_DISPATCH)
    new_hits = text.count(NEW_RATES_DISPATCH)
    if new_hits == 1 and old_hits == 0:
        return 'present'
    if old_hits == 1 and new_hits == 0:
        return 'absent'
    raise PatchError(
        'unexpected rates dispatch layout '
        f'(legacy={old_hits}, slotted={new_hits})'
    )


def _v2_block_state(text: str) -> str:
    if text.count(V2_STANDARD_BLOCK) == 1:
        return 'present'
    if not any(
        name in text
        for name in ('m_nx_rates()', 'm_nx_sim_set()', 'm_nx_sim_status()')
    ):
        return 'absent'
    raise PatchError('partial NX302J_MU300DASH_COMPAT_V2 helper block')


def _button_set_state(text: str) -> str:
    _count(text, BUTTON_SET_DECL, 'six-parameter button_set declaration')
    _count(
        text,
        '        button_set) printf \'%s\' "$INPUT" | "$DASH/buttons" set ;;\n',
        'button_set dispatch',
    )
    return 'present'


def _legacy_data_sim_state(text: str) -> str:
    required = (
        (DATA_SIM_GET_DECL, 'data_sim_get declaration'),
        (DATA_SIM_SET_DECL, 'data_sim_set declaration'),
        (DATA_SIM_STATUS_DECL, 'data_sim_status declaration'),
        (
            '        data_sim_get) "$DASH/data-sim" get ;;\n',
            'data_sim_get dispatch',
        ),
        (
            '        data_sim_set) "$DASH/data-sim" start "$(inp \'@.target\')" ;;\n',
            'data_sim_set dispatch',
        ),
        (
            '        data_sim_status) "$DASH/data-sim" status "$(inp \'@.id\')" ;;\n',
            'data_sim_status dispatch',
        ),
    )
    for needle, label in required:
        _count(text, needle, label)
    return 'present'


def inspect_bytes(raw: bytes, source: str = '<memory>') -> Inspection:
    text = _decode_script(raw)
    sha256 = hashlib.sha256(raw).hexdigest()
    normalized_sha256 = hashlib.sha256(text.encode('utf-8')).hexdigest()
    implementation, revision = _implementation(text)
    if implementation != 'mu300-linux':
        raise PatchError(
            'refusing e5-linux/changxing60 mu300dash: it already uses t551m-sms; '
            'this patch only targets the existing mu300-linux mu300-sms implementation'
        )

    v1_hits = text.count(MARKER_V1)
    v2_hits = text.count(MARKER)
    if v1_hits > 1 or v2_hits > 1:
        raise PatchError(
            'duplicate compatibility marker '
            f'(v1={v1_hits}, v2={v2_hits})'
        )
    if v2_hits == 1 and v1_hits == 0:
        raise PatchError('V2 marker is present without the V1 compatibility base')
    if v2_hits == 1:
        compatibility_version = 2
    elif v1_hits == 1:
        compatibility_version = 1
    else:
        compatibility_version = 0

    patched = compatibility_version > 0
    state = 'patched' if patched else 'patchable'
    if patched:
        _count(text, NEW_SCOPE_BLOCK, 'patched SIM scope block')
        _count(text, OLD_SCOPE_BLOCK, 'unpatched SIM scope block', 0)
        for required, expected in (
            (
                'requested_card=$(printf \'%s\' "$INPUT" | jsonfilter -e \'@.card\' 2>/dev/null)',
                2,
            ),
            ('Conflicting SIM slot and card', 1),
            ('Invalid SIM card', 2),
            ('Missing SIM scope dependency: sim-scope.sh', 1),
        ):
            _count(text, required, 'patched card validation', expected)
    else:
        _count(text, OLD_SCOPE_BLOCK, 'SIM scope block')
        _count(text, NEW_SCOPE_BLOCK, 'patched SIM scope block', 0)
        _count(text, OLD_SMS_LIST_LOCAL, 'sms_list local declaration')

    wifi = _wifi_state(text)
    declaration, projection = _sms_card_state(text)
    if patched and (
        wifi != 'present' or declaration != 'present' or projection != 'present'
    ):
        raise PatchError(
            'marker present but compatibility additions are incomplete '
            f'(wifi={wifi}, sms_send.card={declaration}, sms_list.card={projection})'
        )
    if not patched and (declaration != 'absent' or projection != 'absent'):
        raise PatchError(
            'unmarked SMS compatibility additions are present '
            f'(sms_send.card={declaration}, sms_list.card={projection})'
        )

    early_rates = _rates_early_state(text)
    standard_sim = _standard_sim_state(text)
    rates_slot = _rates_slot_state(text)
    rates_dispatch = _rates_dispatch_state(text)
    v2_block = _v2_block_state(text)
    button_set = _button_set_state(text)
    legacy_data_sim = _legacy_data_sim_state(text)

    if compatibility_version == 2:
        if early_rates != 'absent':
            raise PatchError('V2 marker present but early dashboard-rates entry remains')
        if (
            standard_sim != 'present'
            or rates_slot != 'present'
            or rates_dispatch != 'present'
            or v2_block != 'present'
        ):
            raise PatchError(
                'V2 marker present but standard SIM/rates additions are incomplete '
                f'(sim={standard_sim}, rates_slot={rates_slot}, '
                f'rates_dispatch={rates_dispatch}, block={v2_block})'
            )
        _count(text, 'dashboard-rates', 'legacy dashboard-rates call', 0)
    elif (
        standard_sim != 'absent'
        or rates_slot != 'absent'
        or rates_dispatch != 'absent'
        or v2_block != 'absent'
    ):
        raise PatchError(
            'partial or unmarked V2 SIM/rates additions '
            f'(sim={standard_sim}, rates_slot={rates_slot}, '
            f'rates_dispatch={rates_dispatch}, block={v2_block})'
        )

    return Inspection(
        input=source,
        sha256=sha256,
        normalized_sha256=normalized_sha256,
        implementation=implementation,
        state=state,
        known_revision=revision,
        compatibility_version=compatibility_version,
        wifi_sleep=wifi,
        sms_card_declaration=declaration,
        sms_list_card_projection=projection,
        early_rates=early_rates,
        standard_sim=standard_sim,
        rates_slot=rates_slot,
        rates_dispatch=rates_dispatch,
        button_set_six_params=button_set,
        legacy_data_sim=legacy_data_sim,
        runtime_dependencies=RUNTIME_DEPENDENCIES,
    )


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    _count(text, old, label)
    return text.replace(old, new, 1)


def patch_text(text: str) -> str:
    text = text.replace('\r\n', '\n')
    inspection = inspect_bytes(text.encode('utf-8'))
    if inspection.compatibility_version == 2:
        return text if text.endswith('\n') else text + '\n'

    if inspection.compatibility_version < 1:
        text = _replace_once(
            text, OLD_SCOPE_BLOCK, NEW_SCOPE_BLOCK, 'SIM scope block'
        )
        text = _replace_once(
            text, OLD_SMS_LIST_LOCAL, NEW_SMS_LIST_LOCAL,
            'sms_list local declaration'
        )
        text = _replace_once(
            text, OLD_AWK_CALL, NEW_AWK_CALL, 'sms_list awk invocation'
        )
        text = _replace_once(
            text, OLD_SMS_ROW_PRINTF, NEW_SMS_ROW_PRINTF,
            'sms_list row projection'
        )
        text = _replace_once(
            text, OLD_SMS_SEND_DECL, NEW_SMS_SEND_DECL,
            'sms_send declaration'
        )

        if inspection.wifi_sleep == 'absent':
            _count(text, TRAFFIC_IMPORT_DECL, 'traffic_import declaration anchor')
            text = text.replace(
                TRAFFIC_IMPORT_DECL,
                TRAFFIC_IMPORT_DECL + ''.join(WIFI_SLEEP_DECLS),
                1,
            )
            _count(text, TRAFFIC_DISPATCH_ANCHOR, 'traffic dispatch anchor')
            text = text.replace(
                TRAFFIC_DISPATCH_ANCHOR,
                TRAFFIC_DISPATCH_ANCHOR + WIFI_SLEEP_DISPATCH,
                1,
            )

    if inspection.early_rates == 'present':
        text = _replace_once(
            text, OLD_RATES_EARLY, '', 'early dashboard-rates dispatch'
        )
    text = _replace_once(
        text, OLD_RATES_DISPATCH, NEW_RATES_DISPATCH, 'rates dispatch'
    )

    scope_and_sms_pool = NEW_SCOPE_BLOCK + '\n' + SMS_POOL_ANCHOR
    _count(text, scope_and_sms_pool, 'SMS pool anchor after SIM scope block')
    text = text.replace(
        scope_and_sms_pool,
        NEW_SCOPE_BLOCK + '\n' + V2_STANDARD_BLOCK + '\n' + SMS_POOL_ANCHOR,
        1,
    )
    text = _replace_once(
        text,
        SIM_GET_DECL,
        SIM_GET_DECL + ''.join(V2_SIM_DECLS),
        'sim_get declaration anchor',
    )
    text = _replace_once(
        text, OLD_RATES_DECL, NEW_RATES_DECL, 'rates declaration'
    )

    if not text.endswith('\n'):
        text += '\n'
    return text


def patch_bytes(raw: bytes, source: str = '<memory>') -> tuple[bytes, Inspection]:
    before = inspect_bytes(raw, source=source)
    text = _decode_script(raw)
    patched = patch_text(text)
    data = patched.encode('utf-8')
    after = inspect_bytes(data, source=source)
    return data, after


def _atomic_write(path: Path, data: bytes, mode: int, force: bool) -> None:
    if path.is_symlink():
        raise PatchError('refusing to replace output symlink: ' + str(path))
    if path.exists():
        current = path.lstat()
        if not stat.S_ISREG(current.st_mode):
            raise PatchError('output is not a regular file: ' + str(path))
        if not force:
            raise PatchError('output exists; pass --force to replace it: ' + str(path))
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.', suffix='.tmp', dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, mode)
        except OSError:
            pass
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('source_pos', nargs='?', type=Path, help='existing mu300-linux mu300dash')
    parser.add_argument('--input', dest='source_opt', type=Path, help='same as positional source')
    parser.add_argument('-o', '--output', type=Path, help='new patched mu300dash path')
    parser.add_argument('--force', action='store_true', help='replace an existing output file')
    parser.add_argument(
        '--check',
        action='store_true',
        help='inspect without writing and print compatibility details as JSON',
    )
    parser.add_argument(
        '--dependencies',
        action='store_true',
        help='print target runtime dependencies as JSON without reading an input',
    )
    args = parser.parse_args(argv)
    if args.source_pos is not None and args.source_opt is not None:
        parser.error('specify the input once, either positionally or with --input')
    args.source = args.source_opt or args.source_pos
    if not args.dependencies and args.source is None:
        parser.error('an input mu300dash is required')
    if args.check and args.output is not None:
        parser.error('--check does not accept --output')
    if not args.dependencies and not args.check and args.output is None:
        parser.error('--output is required unless --check/--dependencies is used')
    return args


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    if args.dependencies:
        print(json.dumps(list(RUNTIME_DEPENDENCIES), ensure_ascii=False, indent=2))
        return 0
    source: Path = args.source
    try:
        if not source.is_file():
            raise PatchError('input is not a regular file: ' + str(source))
        raw = source.read_bytes()
        inspection = inspect_bytes(raw, source=str(source))
        if args.check:
            print(json.dumps(inspection.report(), ensure_ascii=False, indent=2))
            return 0
        output: Path = args.output
        if source.resolve() == output.resolve():
            raise PatchError('refusing to overwrite the input; choose a separate --output')
        data, result = patch_bytes(raw, source=str(source))
        mode = stat.S_IMODE(source.stat().st_mode) or 0o755
        _atomic_write(output, data, mode, args.force)
        summary = {
            'input': str(source),
            'output': str(output),
            'implementation': result.implementation,
            'state_before': inspection.state,
            'state_after': result.state,
            'compatibility_version_before': inspection.compatibility_version,
            'compatibility_version_after': result.compatibility_version,
            'sha256_output': hashlib.sha256(data).hexdigest(),
            'wifi_sleep': result.wifi_sleep,
            'sms_card_declaration': result.sms_card_declaration,
            'sms_list_card_projection': result.sms_list_card_projection,
            'early_rates': result.early_rates,
            'standard_sim': result.standard_sim,
            'rates_slot': result.rates_slot,
            'rates_dispatch': result.rates_dispatch,
            'button_set_six_params': result.button_set_six_params,
            'legacy_data_sim': result.legacy_data_sim,
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except (OSError, PatchError) as exc:
        print('patch-mu300dash: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
