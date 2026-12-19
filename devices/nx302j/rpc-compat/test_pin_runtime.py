#!/usr/bin/env python3
"""Offline runtime checks for the NX302J SIM PIN ucode payload.

The OpenWrt ucode interpreter is not available on the development host. These
tests translate the small ucode syntax subset used by the two payload modules
into JavaScript, inject mocked fs/socket/uci/clock APIs, and execute the real
payload source in Node.js. They exercise routing, command validation, bounds
and fail-closed behavior without touching a modem or a device.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


HERE = Path(__file__).resolve().parent
PAYLOAD = HERE / "payload/usr/libexec/unisoc-modem"
CORE_PATH = PAYLOAD / "sim-pin.uc"
ADAPTER_PATH = PAYLOAD / "nx-sim-pin.uc"
RUNNER_PATH = PAYLOAD / "sim-pin"
NODE = shutil.which("node")

T551M_SOCKET = "/run/t551m-at2/cmd.sock"
LEGACY_CLIENT = "/opt/mu300/bin/mu300-at"

QUERY_CPIN = 'AT+SPACTCARD=0;+CPIN?'
QUERY_CLCK = 'AT+SPACTCARD=0;+CLCK="SC",2'
QUERY_PINR = 'AT+SPACTCARD=0;+CPINR="SIM PIN"'
QUERY_PUKR = 'AT+SPACTCARD=0;+CPINR="SIM PUK"'

READY = "+CPIN: READY\r\nOK\r\n"
SIM_PIN = "+CPIN: SIM PIN\r\nOK\r\n"
SIM_PUK = "+CPIN: SIM PUK\r\nOK\r\n"

HARNESS = r"""
'use strict';

const nodeFs = require('node:fs');
const payload = JSON.parse(nodeFs.readFileSync(0, 'utf8'));
const has = (value, key) => Object.prototype.hasOwnProperty.call(value, key);

function ucodeType(value) {
    if (value === null)
        return 'null';
    if (Array.isArray(value))
        return 'array';
    if (typeof value === 'boolean')
        return 'bool';
    if (typeof value === 'number')
        return Number.isInteger(value) ? 'int' : 'double';
    return typeof value;
}

function convertForIn(source) {
    let output = '', offset = 0;
    while (offset < source.length) {
        const found = source.indexOf('for', offset);
        if (found < 0) {
            output += source.slice(offset);
            break;
        }
        output += source.slice(offset, found);
        const header = /^for\s*\(\s*let\s+([A-Za-z_$][\w$]*)\s+in\s+/.exec(
            source.slice(found)
        );
        if (!header) {
            output += source[found];
            offset = found + 1;
            continue;
        }
        const expressionStart = found + header[0].length;
        let depth = 1, cursor = expressionStart;
        for (; cursor < source.length; cursor++) {
            if (source[cursor] === '(')
                depth++;
            else if (source[cursor] === ')' && --depth === 0)
                break;
        }
        if (depth !== 0)
            throw new Error('unbalanced for-in expression');
        const expression = source.slice(expressionStart, cursor);
        output += header[0].replace(/\bin\s+$/, 'of ') + expression + ')';
        offset = cursor + 1;
    }
    return output;
}

function transpile(source, exports) {
    let body = source.replace(/^#!.*\r?\n/, '');
    body = body.replace(/^import\s+.*?;\s*$/gm, '');
    body = body.replace(/\bexport\s+function\b/g, 'function');
    body = body.replace(
        /\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s+in\s+(\[[^\]]*\])/g,
        '__ucIn($1, $2)'
    );
    body = convertForIn(body);
    const helpers = [
        'const __ucIn = (value, values) => ' +
            '(Array.isArray(values) ? values : Object.values(values || {}))' +
            '.includes(value);'
    ].join('\n');
    const tail = exports && exports.length
        ? '\nreturn {' + exports.join(',') + '};'
        : '';
    return helpers + '\n' + body + tail;
}

const state = {
    now: payload.now || 1000,
    files: JSON.parse(JSON.stringify(payload.files || {})),
    stats: JSON.parse(JSON.stringify(payload.stats || {})),
    uci: JSON.parse(JSON.stringify(payload.uci || {})),
    sentCount: 0,
    polls: 0,
    output: null,
    lock: null
};
const calls = {
    connects: [],
    requests: [],
    timing: [],
    popen: [],
    closes: 0,
    mkdir: [],
    open: [],
    lockOps: []
};

function monotonic() {
    const whole = Math.floor(state.now);
    const fraction = Math.round((state.now - whole) * 1e9);
    return [whole, fraction];
}

function takeT551mReply(command) {
    const replies = payload.t551mReplies || {};
    if (!has(replies, command))
        return {status: 0, body: 'OK\r\n'};
    let value = replies[command];
    if (Array.isArray(value)) {
        if (!value.length)
            throw new Error('no remaining t551m reply for ' + command);
        value = value.shift();
    }
    if (typeof value === 'string')
        return {status: 0, body: value};
    return {
        status: value.status === undefined ? 0 : value.status,
        body: value.body === undefined ? '' : value.body,
        mode: value.mode || ''
    };
}

class Peer {
    constructor() {
        this.reply = null;
        this.phase = 0;
        this.closed = false;
    }
    send(data, flags) {
        const parsed = JSON.parse(data);
        calls.requests.push({
            command: parsed.command,
            timeout: parsed.timeout,
            deadline: parsed.deadline,
            plain: parsed.plain,
            keys: Object.keys(parsed).sort(),
            flags,
            connectedAt: calls.connects[calls.connects.length - 1].now
        });
        calls.timing.push(state.now);
        this.reply = takeT551mReply(parsed.command);
        state.sentCount++;
        if (payload.dropOwnerAfterSend === state.sentCount)
            delete state.files['/proc/net/unix'];
        return payload.shortSend ? data.length - 1 : data.length;
    }
    poll(timeout) {
        state.polls++;
        if (this.reply && this.reply.mode === 'poll-null') {
            state.now += payload.pollAdvance || 1;
            return null;
        }
        if (this.reply && this.reply.mode === 'timeout') {
            state.now += payload.pollAdvance || 1;
            return [[this, socketMock.POLLIN]];
        }
        if (!this.reply || this.phase === 0)
            return [[this, socketMock.POLLIN]];
        if (this.phase === 1)
            return [[this, this.reply.mode === 'error'
                ? socketMock.POLLERR : socketMock.POLLHUP]];
        return [[this, socketMock.POLLHUP]];
    }
    recv(length, flags) {
        if (!this.reply)
            return '';
        if (this.reply.mode === 'timeout') {
            this.phase = 1;
            return null;
        }
        if (this.reply.mode === 'error') {
            this.phase = 1;
            return null;
        }
        if (this.phase === 0) {
            this.phase = 1;
            return this.reply.status + '\n' + this.reply.body;
        }
        return '';
    }
    close() {
        if (!this.closed) {
            this.closed = true;
            calls.closes++;
        }
    }
}

const socketMock = {
    MSG_NOSIGNAL: 0x4000,
    MSG_DONTWAIT: 0x40,
    POLLIN: 1,
    POLLERR: 8,
    POLLHUP: 16,
    connect(options, host, unused, timeout) {
        calls.connects.push({
            path: options && options.path,
            timeout,
            now: state.now
        });
        if (payload.connectAllowed === false)
            return null;
        return new Peer();
    },
    poll(milliseconds, peer) {
        if (!payload.pollAdvance)
            state.now += milliseconds / 1000;
        else if (!(peer.reply && (peer.reply.mode === 'timeout' ||
                                  peer.reply.mode === 'poll-null')))
            state.now += milliseconds / 1000;
        return peer.poll(milliseconds);
    }
};

const fsMock = {
    readfile(path) {
        return has(state.files, path) ? state.files[path] : null;
    },
    stat(path) {
        return has(state.stats, path) ? state.stats[path] : null;
    },
    mkdir(path, mode) {
        calls.mkdir.push({path, mode});
        return true;
    },
    open(path, flags, mode) {
        calls.open.push({path, flags, mode});
        if (payload.lockAvailable === false)
            return null;
        state.lock = {
            lock(kind) {
                calls.lockOps.push(kind);
                return payload.lockBusy !== true;
            },
            close() {
                calls.lockOps.push('close');
                return 0;
            }
        };
        return state.lock;
    },
    popen(command, mode) {
        calls.popen.push({command, mode});
        if (payload.legacyDropAfterPopen === calls.popen.length)
            delete state.stats['/proc/123'];
        const matched = /-t 4 '([^']+)'/.exec(command);
        const at = matched ? matched[1] : '';
        const replies = payload.legacyReplies || {};
        const body = has(replies, at) ? replies[at] : 'OK\r\n';
        return {
            read() { return body; },
            close() { return 0; }
        };
    }
};

const cursor = () => ({
    get(file, section, option) {
        if (file !== 'unisoc_modem' || section !== 'main')
            return null;
        if (payload.uciThrows)
            throw new Error('uci unavailable');
        return has(state.uci, option) ? state.uci[option] : null;
    }
});

const trim = value => String(value == null ? '' : value).trim();
const split = (value, delimiter) => String(value).split(delimiter);
const match = (value, expression) => String(value).match(expression);
const length = value => value == null ? 0 : value.length;
const int = value => Number.parseInt(value, 10);
const substr = (value, start, size) =>
    size === undefined
        ? String(value).substr(start)
        : String(value).substr(start, size);
const index = (value, needle) => String(value).indexOf(needle);
const sprintf = (format, value) => {
    if (format !== '%J\n')
        throw new Error('unsupported sprintf format: ' + format);
    return JSON.stringify(value) + '\n';
};
const clock = () => monotonic();
const printf = (format, value) => {
    if (format !== '%J\n')
        throw new Error('unsupported printf format: ' + format);
    state.output = JSON.stringify(value) + '\n';
};

function compileCore() {
    const body = transpile(payload.coreSource, ['handle']);
    return new Function(
        'fs', 'trim', 'split', 'match', 'length', 'int', 'type', 'substr',
        'index',
        body
    )(
        fsMock, trim, split, match, length, int, ucodeType, substr, index
    );
}

function compileAdapter(handle) {
    const body = transpile(payload.adapterSource, ['run']);
    return new Function(
        'fs', 'socket', 'cursor', 'handle', 'trim', 'split', 'match', 'length',
        'substr', 'index', 'sprintf', 'clock', 'type',
        body
    )(
        fsMock, socketMock, cursor, handle, trim, split, match, length, substr,
        index, sprintf, clock, ucodeType
    );
}

function compileRunner(run) {
    const body = transpile(payload.runnerSource, []);
    const ARGV = payload.runnerArgv || [];
    return new Function(
        'fs', 'json', 'type', 'ARGV', 'printf', 'run',
        body
    )(
        fsMock, JSON.parse, ucodeType, ARGV, printf, run
    );
}

let result;
try {
    if (payload.mode === 'runner') {
        state.files['/dev/stdin'] = payload.runnerStdin || '{}';
        const runnerRun = (method, args) => {
            if (payload.runnerThrows)
                throw new Error('simulated failure');
            return {ok: 1, method, args};
        };
        compileRunner(runnerRun);
        result = state.output == null ? null : JSON.parse(state.output);
    } else {
        const core = compileCore();
        const adapter = compileAdapter(core.handle);
        result = adapter.run(payload.method, payload.args || {});
    }
} catch (error) {
    result = {__js_error__: String(error && error.stack || error)};
}

console.log(JSON.stringify({result, calls}));
"""


def t551m_fixture() -> dict:
    return {
        "files": {
            "/proc/net/unix": (
                "Num RefCount Protocol Flags Type St Inode Path\n"
                "0000000000000000: 00000002 00000000 00010000 0001 01 "
                "4242 " + T551M_SOCKET + "\n"
            )
        },
        "stats": {
            "/run/t551m-at2": {"type": "directory", "mode": 0o040700},
            T551M_SOCKET: {"type": "socket", "mode": 0o140700},
        },
        "uci": {"sim_slots": "1"},
    }


def legacy_fixture(slot: str = "0") -> dict:
    directory = "/run/mu300-at4" if slot == "1" else "/run/mu300-at"
    return {
        "files": {
            directory + "/owner/pid": "123\n",
            "/proc/123/cmdline": "/bin/sh\x00/opt/mu300/bin/mu300-atd\x00",
            LEGACY_CLIENT: (
                "#!/bin/sh\n"
                "# MU300_AT_DIR MU300_AT_DAEMON_ONLY MU300_AT_LOCK_WAIT\n"
            ),
        },
        "stats": {
            directory + "/cmd": {"type": "fifo", "mode": 0o10600},
            directory + "/owner/pid": {"type": "file", "mode": 0o100644},
            "/proc/123": {"type": "directory", "mode": 0o040755},
            LEGACY_CLIENT: {"type": "file", "mode": 0o100755},
        },
        "uci": {"sim_slots": "2"},
    }


def merge(*fixtures: dict) -> dict:
    result: dict = {"files": {}, "stats": {}, "uci": {}}
    for fixture in fixtures:
        for key in ("files", "stats", "uci"):
            result[key].update(fixture.get(key, {}))
    return result


@unittest.skipUnless(NODE, "Node.js is required for the ucode simulation")
class RuntimeTests(unittest.TestCase):
    def invoke(
        self,
        method: str,
        args: dict,
        fixture: dict,
        **options,
    ) -> dict:
        payload = {
            "coreSource": CORE_PATH.read_text(encoding="utf-8"),
            "adapterSource": ADAPTER_PATH.read_text(encoding="utf-8"),
            "runnerSource": RUNNER_PATH.read_text(encoding="utf-8"),
            "method": method,
            "args": args,
            **fixture,
            **options,
        }
        completed = subprocess.run(
            [NODE, "-e", HARNESS],
            input=json.dumps(payload),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout + completed.stderr,
        )
        value = json.loads(completed.stdout)
        self.assertNotIn("__js_error__", value["result"], value["result"])
        return value

    def invoke_runner(
        self,
        stdin: str,
        argv: list[str],
        **options,
    ) -> dict:
        fixture = {"files": {}, "stats": {}, "uci": {}}
        return self.invoke(
            "ignored",
            {},
            fixture,
            mode="runner",
            runnerStdin=stdin,
            runnerArgv=argv,
            **options,
        )

    def test_t551m_get_queries_are_scoped_and_bounded(self):
        fixture = t551m_fixture()
        replies = {
            QUERY_CPIN: READY,
            QUERY_CLCK: '+CLCK: 1\r\nOK\r\n',
            QUERY_PINR: '+CPINR: SIM PIN,3,3\r\nOK\r\n',
            QUERY_PUKR: '+CPINR: SIM PUK,10,10\r\nOK\r\n',
        }
        value = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            fixture,
            t551mReplies=replies,
        )
        self.assertEqual(
            value["result"],
            {
                "ok": 1,
                "state": "READY",
                "enabled": True,
                "retries": {
                    "pin": {"remaining": 3, "total": 3},
                    "puk": {"remaining": 10, "total": 10},
                },
            },
        )
        calls = value["calls"]
        self.assertEqual(len(calls["connects"]), 4)
        for connect in calls["connects"]:
            self.assertEqual(connect["path"], T551M_SOCKET)
            self.assertEqual(connect["timeout"], 250)
        self.assertEqual(
            [request["command"] for request in calls["requests"]],
            [QUERY_CPIN, QUERY_CLCK, QUERY_PINR, QUERY_PUKR],
        )
        for connected, request in zip(calls["connects"], calls["requests"]):
            self.assertEqual(
                request["keys"],
                ["command", "deadline", "plain", "timeout"],
            )
            self.assertEqual(request["timeout"], 4)
            self.assertIs(request["plain"], True)
            self.assertAlmostEqual(
                request["deadline"] - connected["now"],
                12.0,
                places=6,
            )
        self.assertEqual(calls["closes"], 4)

    def test_t551m_slot1_requires_dual_sim_and_uses_slot_prefix(self):
        fixture = t551m_fixture()
        single = self.invoke(
            "sim_pin_get",
            {"slot": "1"},
            fixture,
            t551mReplies={},
        )
        self.assertEqual(single["result"]["unsupported"], 1)
        self.assertIn("未配置", single["result"]["error"])
        self.assertEqual(single["calls"]["connects"], [])

        dual_fixture = t551m_fixture()
        dual_fixture["uci"]["sim_slots"] = "2"
        dual = self.invoke(
            "sim_pin_get",
            {"slot": "1"},
            dual_fixture,
            t551mReplies={
                'AT+SPACTCARD=1;+CPIN?': READY,
                'AT+SPACTCARD=1;+CLCK="SC",2': "+CLCK: 0\r\nOK\r\n",
                'AT+SPACTCARD=1;+CPINR="SIM PIN"':
                    "+CPINR: SIM PIN,3,3\r\nOK\r\n",
                'AT+SPACTCARD=1;+CPINR="SIM PUK"':
                    "+CPINR: SIM PUK,10,10\r\nOK\r\n",
            },
        )
        self.assertEqual(dual["result"]["ok"], 1)
        self.assertEqual(dual["result"]["enabled"], False)
        self.assertEqual(len(dual["calls"]["requests"]), 4)
        for request in dual["calls"]["requests"]:
            self.assertTrue(
                request["command"].startswith("AT+SPACTCARD=1;")
            )

        broken_uci = self.invoke(
            "sim_pin_get",
            {"slot": "1"},
            fixture,
            uciThrows=True,
            t551mReplies={},
        )
        self.assertEqual(broken_uci["result"]["unsupported"], 1)
        self.assertEqual(broken_uci["calls"]["connects"], [])

    def test_t551m_write_methods_match_upstream_sequences(self):
        cases = {
            "sim_pin_unlock-pin": {
                "method": "sim_pin_unlock",
                "args": {
                    "slot": "0",
                    "kind": "SIM PIN",
                    "pin": "1234",
                    "new_pin": "",
                },
                "replies": {
                    QUERY_CPIN: [SIM_PIN, READY],
                    'AT+SPACTCARD=0;+CPIN="1234"': "OK\r\n",
                },
                "commands": [
                    QUERY_CPIN,
                    'AT+SPACTCARD=0;+CPIN="1234"',
                    QUERY_CPIN,
                ],
                "result": {"ok": 1, "state": "READY"},
            },
            "sim_pin_unlock-puk": {
                "method": "sim_pin_unlock",
                "args": {
                    "slot": "0",
                    "kind": "SIM PUK",
                    "pin": "12345678",
                    "new_pin": "4321",
                },
                "replies": {
                    QUERY_CPIN: [SIM_PUK, READY],
                    'AT+SPACTCARD=0;+CPIN="12345678","4321"': "OK\r\n",
                },
                "commands": [
                    QUERY_CPIN,
                    'AT+SPACTCARD=0;+CPIN="12345678","4321"',
                    QUERY_CPIN,
                ],
                "result": {"ok": 1, "state": "READY"},
            },
            "sim_pin_set-enable": {
                "method": "sim_pin_set",
                "args": {"slot": "0", "enabled": True, "pin": "1234"},
                "replies": {
                    QUERY_CPIN: READY,
                    'AT+SPACTCARD=0;+CLCK="SC",1,"1234"': "OK\r\n",
                },
                "commands": [
                    QUERY_CPIN,
                    'AT+SPACTCARD=0;+CLCK="SC",1,"1234"',
                ],
                "result": {"ok": 1},
            },
            "sim_pin_set-disable": {
                "method": "sim_pin_set",
                "args": {"slot": "0", "enabled": False, "pin": "1234"},
                "replies": {
                    QUERY_CPIN: READY,
                    'AT+SPACTCARD=0;+CLCK="SC",0,"1234"': "OK\r\n",
                },
                "commands": [
                    QUERY_CPIN,
                    'AT+SPACTCARD=0;+CLCK="SC",0,"1234"',
                ],
                "result": {"ok": 1},
            },
            "sim_pin_change": {
                "method": "sim_pin_change",
                "args": {
                    "slot": "0",
                    "pin": "1234",
                    "new_pin": "5678",
                },
                "replies": {
                    QUERY_CPIN: READY,
                    'AT+SPACTCARD=0;+CPWD="SC","1234","5678"': "OK\r\n",
                },
                "commands": [
                    QUERY_CPIN,
                    'AT+SPACTCARD=0;+CPWD="SC","1234","5678"',
                ],
                "result": {"ok": 1},
            },
        }
        for name, case in cases.items():
            with self.subTest(name=name):
                value = self.invoke(
                    case["method"],
                    case["args"],
                    t551m_fixture(),
                    t551mReplies=case["replies"],
                )
                self.assertEqual(value["result"], case["result"])
                self.assertEqual(
                    [request["command"] for request in value["calls"]["requests"]],
                    case["commands"],
                )

    def test_validation_runs_before_selecting_an_owner(self):
        fixture = {"files": {}, "stats": {}, "uci": {"sim_slots": "1"}}
        cases = [
            ("sim_pin_get", {"slot": "9"}, "SIM 卡槽无效"),
            (
                "sim_pin_set",
                {"slot": "0", "enabled": True, "pin": "12a4"},
                "PIN 应为 4–8 位数字",
            ),
            (
                "sim_pin_set",
                {"slot": "0", "enabled": "yes", "pin": "1234"},
                "PIN 应为 4–8 位数字",
            ),
            (
                "sim_pin_change",
                {"slot": "0", "pin": "1234", "new_pin": "123"},
                "PIN 应为 4–8 位数字",
            ),
            (
                "sim_pin_unlock",
                {
                    "slot": "0",
                    "kind": "SIM PUK",
                    "pin": "1234567",
                    "new_pin": "4321",
                },
                "PIN 应为 4–8 位数字，PUK 应为 8 位数字",
            ),
            (
                "sim_pin_unlock",
                {
                    "slot": "0",
                    "kind": "OTHER",
                    "pin": "12345678",
                    "new_pin": "4321",
                },
                "PIN 应为 4–8 位数字，PUK 应为 8 位数字",
            ),
        ]
        for method, args, message in cases:
            with self.subTest(method=method, args=args):
                value = self.invoke(
                    method,
                    args,
                    fixture,
                    t551mReplies={},
                )
                self.assertEqual(value["result"]["ok"], 0)
                self.assertIn(message, value["result"]["error"])
                self.assertEqual(value["calls"]["connects"], [])
                self.assertEqual(value["calls"]["popen"], [])

    def test_t551m_failure_is_bounded_not_retried_and_redacted(self):
        write_error = self.invoke(
            "sim_pin_unlock",
            {
                "slot": "0",
                "kind": "SIM PIN",
                "pin": "1234",
                "new_pin": "",
            },
            t551m_fixture(),
            t551mReplies={
                QUERY_CPIN: SIM_PIN,
                'AT+SPACTCARD=0;+CPIN="1234"': "+CME ERROR: 3\r\n",
            },
        )
        self.assertEqual(write_error["result"], {"ok": 0, "error": "CME 3"})
        self.assertEqual(
            [request["command"] for request in write_error["calls"]["requests"]],
            [QUERY_CPIN, 'AT+SPACTCARD=0;+CPIN="1234"'],
        )
        self.assertNotIn("1234", json.dumps(write_error["result"]))
        self.assertEqual(write_error["calls"]["closes"], 2)

        timeout = self.invoke(
            "sim_pin_change",
            {"slot": "0", "pin": "1234", "new_pin": "5678"},
            t551m_fixture(),
            t551mReplies={
                QUERY_CPIN: {
                    "status": 0,
                    "body": "",
                    "mode": "timeout",
                }
            },
            pollAdvance=1,
        )
        self.assertEqual(timeout["result"]["ok"], 0)
        self.assertNotIn("1234", json.dumps(timeout["result"]))
        self.assertNotIn("5678", json.dumps(timeout["result"]))
        self.assertEqual(len(timeout["calls"]["requests"]), 1)
        self.assertEqual(timeout["calls"]["closes"], 1)

        failed_status = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            t551m_fixture(),
            t551mReplies={
                QUERY_CPIN: {"status": 1, "body": "AT timeout"},
            },
        )
        self.assertEqual(failed_status["result"]["ok"], 0)
        self.assertEqual(len(failed_status["calls"]["requests"]), 1)

        short_send = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            t551m_fixture(),
            t551mReplies={QUERY_CPIN: READY},
            shortSend=True,
        )
        self.assertEqual(short_send["result"]["ok"], 0)
        self.assertEqual(len(short_send["calls"]["requests"]), 1)
        self.assertEqual(short_send["calls"]["closes"], 1)

    def test_t551m_poll_errors_and_missing_owner_fail_closed(self):
        for mode in ("error", "poll-null"):
            with self.subTest(mode=mode):
                value = self.invoke(
                    "sim_pin_get",
                    {"slot": "0"},
                    t551m_fixture(),
                    t551mReplies={
                        QUERY_CPIN: {"status": 0, "body": "", "mode": mode}
                    },
                    pollAdvance=1,
                )
                self.assertEqual(value["result"]["ok"], 0)
                self.assertEqual(len(value["calls"]["requests"]), 1)
                self.assertEqual(value["calls"]["closes"], 1)

        no_connect = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            t551m_fixture(),
            t551mReplies={QUERY_CPIN: READY},
            connectAllowed=False,
        )
        self.assertEqual(no_connect["result"]["ok"], 0)
        self.assertEqual(len(no_connect["calls"]["connects"]), 1)
        self.assertEqual(no_connect["calls"]["closes"], 0)

    def test_t551m_rechecks_owner_before_every_command(self):
        write_lost = self.invoke(
            "sim_pin_unlock",
            {
                "slot": "0",
                "kind": "SIM PIN",
                "pin": "1234",
                "new_pin": "",
            },
            t551m_fixture(),
            t551mReplies={QUERY_CPIN: SIM_PIN},
            dropOwnerAfterSend=1,
        )
        self.assertEqual(write_lost["result"]["ok"], 0)
        self.assertEqual(
            [request["command"] for request in write_lost["calls"]["requests"]],
            [QUERY_CPIN],
        )

        get_lost = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            t551m_fixture(),
            t551mReplies={QUERY_CPIN: READY},
            dropOwnerAfterSend=1,
        )
        self.assertEqual(len(get_lost["calls"]["requests"]), 1)
        self.assertIsNone(get_lost["result"]["enabled"])
        self.assertIsNone(get_lost["result"]["retries"]["pin"])

    def test_ambiguous_or_missing_owners_are_rejected(self):
        ambiguous = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            merge(t551m_fixture(), legacy_fixture("0")),
            t551mReplies={QUERY_CPIN: READY},
        )
        self.assertEqual(ambiguous["result"]["unsupported"], 1)
        self.assertIn("多个", ambiguous["result"]["error"])
        self.assertEqual(ambiguous["calls"]["connects"], [])
        self.assertEqual(ambiguous["calls"]["popen"], [])

        missing = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            {"files": {}, "stats": {}, "uci": {"sim_slots": "1"}},
            t551mReplies={},
        )
        self.assertEqual(missing["result"]["unsupported"], 1)
        self.assertEqual(missing["calls"]["connects"], [])
        self.assertEqual(missing["calls"]["popen"], [])

        for path, mode in (
            ("/run/t551m-at2", 0o040770),
            (T551M_SOCKET, 0o140707),
        ):
            with self.subTest(open_owner_mode=path):
                fixture = t551m_fixture()
                fixture["stats"][path]["mode"] = mode
                value = self.invoke(
                    "sim_pin_get",
                    {"slot": "0"},
                    fixture,
                    t551mReplies={QUERY_CPIN: READY},
                )
                self.assertEqual(value["result"]["unsupported"], 1)
                self.assertEqual(value["calls"]["connects"], [])

    def test_legacy_status_is_read_only_and_writes_are_unsupported(self):
        replies = {
            QUERY_CPIN: READY,
            QUERY_CLCK: '+CLCK: 1\r\nOK\r\n',
            QUERY_PINR: '+CPINR: SIM PIN,3,3\r\nOK\r\n',
            QUERY_PUKR: '+CPINR: SIM PUK,10,10\r\nOK\r\n',
        }
        read = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            legacy_fixture("0"),
            legacyReplies=replies,
        )
        self.assertEqual(read["result"]["ok"], 1)
        self.assertEqual(read["result"]["state"], "READY")
        self.assertEqual(len(read["calls"]["popen"]), 4)
        for index, call in enumerate(read["calls"]["popen"]):
            command = call["command"]
            self.assertEqual(call["mode"], "r")
            self.assertIn("MU300_AT_DIR=/run/mu300-at", command)
            self.assertIn("MU300_AT_DAEMON_ONLY=1", command)
            self.assertIn("MU300_AT_LOCK_WAIT=1", command)
            self.assertIn(LEGACY_CLIENT + " -t 4", command)
            self.assertIn(
                "AT+SPACTCARD=0;" + (
                    "+CPIN?",
                    "+CLCK=\"SC\",2",
                    "+CPINR=\"SIM PIN\"",
                    "+CPINR=\"SIM PUK\"",
                )[index],
                command,
            )

        writes = [
            (
                "sim_pin_unlock",
                {
                    "slot": "0",
                    "kind": "SIM PIN",
                    "pin": "1234",
                    "new_pin": "",
                },
            ),
            (
                "sim_pin_set",
                {"slot": "0", "enabled": True, "pin": "1234"},
            ),
            (
                "sim_pin_change",
                {"slot": "0", "pin": "1234", "new_pin": "5678"},
            ),
        ]
        for method, args in writes:
            with self.subTest(method=method):
                value = self.invoke(
                    method,
                    args,
                    legacy_fixture("0"),
                    legacyReplies=replies,
                )
                self.assertEqual(value["result"]["ok"], 0)
                self.assertEqual(value["result"]["unsupported"], 1)
                self.assertIn("旧 mu300cell", value["result"]["error"])
                self.assertEqual(value["calls"]["popen"], [])
                self.assertEqual(value["calls"]["connects"], [])

        invalid = self.invoke(
            "sim_pin_change",
            {"slot": "0", "pin": "1234", "new_pin": "x"},
            legacy_fixture("0"),
            legacyReplies=replies,
        )
        self.assertEqual(invalid["result"]["ok"], 0)
        self.assertNotIn("unsupported", invalid["result"])
        self.assertIn("PIN 应为", invalid["result"]["error"])
        self.assertEqual(invalid["calls"]["popen"], [])

        wrong_slot = self.invoke(
            "sim_pin_get",
            {"slot": "1"},
            legacy_fixture("0"),
            legacyReplies=replies,
        )
        self.assertEqual(wrong_slot["result"]["unsupported"], 1)
        self.assertEqual(wrong_slot["calls"]["popen"], [])

        stopped_owner = self.invoke(
            "sim_pin_get",
            {"slot": "0"},
            legacy_fixture("0"),
            legacyReplies=replies,
            legacyDropAfterPopen=1,
        )
        self.assertEqual(len(stopped_owner["calls"]["popen"]), 1)
        self.assertIsNone(stopped_owner["result"]["retries"]["pin"])

        for mutation in (
            "non-executable",
            "group-writable",
            "missing-marker",
            "wrong-process",
        ):
            with self.subTest(mutation=mutation):
                fixture = legacy_fixture("0")
                if mutation == "non-executable":
                    fixture["stats"][LEGACY_CLIENT]["mode"] = 0o100644
                elif mutation == "group-writable":
                    fixture["stats"][LEGACY_CLIENT]["mode"] = 0o100775
                elif mutation == "missing-marker":
                    fixture["files"][LEGACY_CLIENT] = "#!/bin/sh\n"
                else:
                    fixture["files"]["/proc/123/cmdline"] = (
                        "/bin/sh\x00/unrelated\x00"
                    )
                value = self.invoke(
                    "sim_pin_get",
                    {"slot": "0"},
                    fixture,
                    legacyReplies=replies,
                )
                self.assertEqual(value["result"]["ok"], 0)
                self.assertEqual(value["calls"]["popen"], [])
                self.assertEqual(value["calls"]["connects"], [])

    def test_runner_keeps_upstream_lock_and_slot_contract(self):
        fixture = {"files": {}, "stats": {}, "uci": {}}
        valid = self.invoke(
            "ignored",
            {},
            fixture,
            mode="runner",
            runnerStdin=json.dumps({"slot": "1"}),
            runnerArgv=["sim_pin_get"],
        )
        self.assertEqual(
            valid["result"],
            {
                "ok": 1,
                "method": "sim_pin_get",
                "args": {"slot": "1"},
            },
        )
        self.assertEqual(
            valid["calls"]["mkdir"],
            [{"path": "/var/lock", "mode": 0o755}],
        )
        self.assertEqual(
            valid["calls"]["open"],
            [
                {
                    "path": "/var/lock/unisoc-sim-pin-1",
                    "flags": "w",
                    "mode": 0o600,
                }
            ],
        )
        self.assertEqual(valid["calls"]["lockOps"], ["xn", "close"])

        bad_slot = self.invoke(
            "ignored",
            {},
            fixture,
            mode="runner",
            runnerStdin=json.dumps({"slot": "2"}),
            runnerArgv=["sim_pin_get"],
        )
        self.assertEqual(bad_slot["result"]["ok"], 0)
        self.assertIn("SIM 卡槽无效", bad_slot["result"]["error"])
        self.assertEqual(bad_slot["calls"]["open"], [])

        busy = self.invoke(
            "ignored",
            {},
            fixture,
            mode="runner",
            runnerStdin=json.dumps({"slot": "0"}),
            runnerArgv=["sim_pin_get"],
            lockBusy=True,
        )
        self.assertEqual(busy["result"]["ok"], 0)
        self.assertIn("另一项", busy["result"]["error"])
        self.assertEqual(busy["calls"]["lockOps"], ["xn", "close"])

        failing = self.invoke(
            "ignored",
            {},
            fixture,
            mode="runner",
            runnerStdin=json.dumps({"slot": "0"}),
            runnerArgv=["sim_pin_get"],
            runnerThrows=True,
        )
        self.assertEqual(failing["result"]["ok"], 0)
        self.assertIn("后端错误", failing["result"]["error"])
        self.assertEqual(failing["calls"]["lockOps"], ["xn", "close"])


if __name__ == "__main__":
    unittest.main()
