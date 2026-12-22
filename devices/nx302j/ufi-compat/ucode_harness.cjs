'use strict';

// Offline Node.js emulation for nx-ufi-bridge.uc and the standard UCI hotspot
// module it imports. It records module delegation without claiming ABI parity.
// It is not a libucode parser and cannot validate OpenWrt ABI compatibility.

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const args = process.argv.slice(2);
const bridgePath = args[0] || process.env.UFI_HARNESS_BRIDGE
    || path.join(__dirname, 'nx-ufi-bridge.uc');
const scenarioText = args[1]
    ? fs.readFileSync(args[1], 'utf8')
    : (process.env.UFI_HARNESS_SCENARIO || '{}');
const scenario = JSON.parse(scenarioText);
const trace = process.env.UFI_HARNESS_TRACE === '1' || scenario.trace === true;
const stdinText = fs.readFileSync(0, 'utf8');

const clone = value => value === undefined
    ? null
    : JSON.parse(JSON.stringify(value));

const original = fs.readFileSync(bridgePath, 'utf8')
    .replace(/^#![^\n]*\n?/, '')
    .replace(/^\s*import\s+[^;\n]+;?\s*$/gm, '');

// JavaScript regex literals do not understand POSIX character classes.
// The bridge's only use is /[[:cntrl:]]/ for SSID validation.
const source = original.replace(/\[\[:cntrl:\]\]/g, '[\\x00-\\x1f\\x7f]');

let capturedOutput = '';
const hotspotCalls = [];
const cursorCalls = [];

function ucodeType(value) {
    if (value === null || value === undefined) return 'null';
    if (Array.isArray(value)) return 'array';
    if (typeof value === 'boolean') return 'bool';
    if (typeof value === 'string') return 'string';
    if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'double';
    if (typeof value === 'function') return 'function';
    return 'object';
}

function ucodeLength(value) {
    if (value === null || value === undefined) return 0;
    if (typeof value === 'string' || Array.isArray(value)) return value.length;
    if (typeof value === 'object') return Object.keys(value).length;
    return 0;
}

function ucodeInt(value, base) {
    if (typeof value === 'boolean') return value ? 1 : 0;
    if (typeof value === 'number') return Math.trunc(value);
    if (base !== undefined) {
        const parsed = parseInt(String(value), Number(base));
        return Number.isNaN(parsed) ? 0 : parsed;
    }
    const parsed = Number(String(value));
    return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
}

function ucodeMatch(value, expression) {
    expression.lastIndex = 0;
    const found = expression.exec(String(value));
    return found ? Array.from(found) : null;
}

function ucodeSprintf(format, ...values) {
    let at = 0;
    return String(format).replace(/%([%Jsd])/g, (token, code) => {
        if (code === '%') return '%';
        const value = values[at++];
        if (code === 'J') return JSON.stringify(value === undefined ? null : value);
        if (code === 'd') return String(ucodeInt(value));
        return value === null || value === undefined ? '' : String(value);
    });
}

function cursor() {
    const value = { kind: 'uci-cursor' };
    cursorCalls.push(value);
    return value;
}

const hotspot = {
    ufi_fields() {
        hotspotCalls.push({ method: 'ufi_fields' });
        if (scenario.hotspotFieldsThrow === true)
            throw new Error('simulated hotspot field failure');
        if (!Object.prototype.hasOwnProperty.call(scenario, 'hotspotFields'))
            return null;
        return clone(scenario.hotspotFields);
    },
    ufi_action(cursorValue, form) {
        hotspotCalls.push({
            method: 'ufi_action',
            form: clone(form),
        });
        if (scenario.hotspotActionThrow === true)
            throw new Error('simulated hotspot action failure');
        if (!Object.prototype.hasOwnProperty.call(scenario, 'hotspotActionResult'))
            return null;
        return clone(scenario.hotspotActionResult);
    },
    kano_status() {
        hotspotCalls.push({ method: 'kano_status' });
        if (scenario.hotspotKanoStatusThrow === true)
            throw new Error('simulated kano status failure');
        return clone(scenario.hotspotKanoStatus);
    },
    kano_set(cursorValue, enabled) {
        hotspotCalls.push({ method: 'kano_set', enabled });
        if (scenario.hotspotKanoSetThrow === true)
            throw new Error('simulated kano set failure');
        return clone(scenario.hotspotKanoSetResult);
    },
    kano_configure(cursorValue, changes) {
        hotspotCalls.push({ method: 'kano_configure', changes: clone(changes) });
        if (scenario.hotspotKanoConfigureThrow === true)
            throw new Error('simulated kano configure failure');
        return clone(scenario.hotspotKanoConfigureResult);
    },
};

const fsModule = {
    stdin: {
        read() {
            return stdinText;
        },
    },
};

const sandbox = {
    fs: fsModule,
    cursor,
    hotspot,
    print(...values) {
        capturedOutput += values
            .map(value => value === null || value === undefined ? '' : String(value))
            .join(' ');
    },
    sprintf: ucodeSprintf,
    type: ucodeType,
    length: ucodeLength,
    index(haystack, needle) {
        if (Array.isArray(haystack)) return haystack.indexOf(needle);
        return String(haystack).indexOf(String(needle));
    },
    trim(value) {
        return value === null || value === undefined ? '' : String(value).trim();
    },
    lc(value) {
        return value === null || value === undefined ? '' : String(value).toLowerCase();
    },
    uc(value) {
        return value === null || value === undefined ? '' : String(value).toUpperCase();
    },
    match: ucodeMatch,
    substr(value, offset, count) {
        if (count === undefined) return String(value).slice(Number(offset));
        return String(value).slice(Number(offset), Number(offset) + Number(count));
    },
    ord(value, offset) {
        const code = String(value).charCodeAt(Number(offset));
        return Number.isNaN(code) ? 0 : code;
    },
    chr(value) {
        return String.fromCharCode(Number(value) & 0xff);
    },
    int: ucodeInt,
    exists(object, key) {
        return object !== null && object !== undefined
            && Object.prototype.hasOwnProperty.call(object, key);
    },
    keys(object) {
        return object === null || object === undefined ? [] : Object.keys(object);
    },
    push(array, value) {
        array.push(value);
        return array.length;
    },
    json(value) {
        return JSON.parse(String(value));
    },
    printf(format, ...values) {
        capturedOutput += ucodeSprintf(format, ...values);
    },
};

try {
    vm.runInNewContext(source, vm.createContext(sandbox), {
        filename: bridgePath,
    });
} catch (error) {
    process.stderr.write(String(error && error.stack ? error.stack : error) + '\n');
    process.exit(1);
}

if (trace || scenario.traceFile) {
    let parsed = null;
    let parseFailure = null;
    try {
        parsed = JSON.parse(capturedOutput);
    } catch (error) {
        parseFailure = error && error.message ? error.message : String(error);
    }
    const report = {
        result: parsed,
        parseFailure,
        raw: capturedOutput,
        hotspotCalls,
        cursorCalls,
    };
    if (scenario.traceFile) {
        fs.writeFileSync(scenario.traceFile, JSON.stringify(report), 'utf8');
    }
    if (trace) {
        process.stdout.write(JSON.stringify(report));
    } else {
        process.stdout.write(capturedOutput);
    }
} else {
    process.stdout.write(capturedOutput);
}
