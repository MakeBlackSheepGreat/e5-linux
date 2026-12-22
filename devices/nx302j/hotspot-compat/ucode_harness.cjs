'use strict';

// Offline JavaScript compatibility harness for the small ucode modules used
// by this compatibility directory. It validates control flow and data mapping,
// not the real libucode parser, ABI, or OpenWrt runtime.

const fs = require('node:fs');
const vm = require('node:vm');

const scenario = JSON.parse(fs.readFileSync(0, 'utf8'));
const original = String(scenario.source || '');
let capturedOutput = '';
const bridgeCalls = [];
const exported = [];
for (const found of original.matchAll(/export\s+function\s+([A-Za-z_$][A-Za-z0-9_$]*)/g)) {
    exported.push(found[1]);
}
let source = original
    .replace(/^#![^\n]*\n?/, '')
    .replace(/^\s*import\s+[^;\n]+;?\s*$/gm, '')
    .replace(/\bexport\s+function\s+/g, 'function ')
    .replace(/\bexport\s+const\s+/g, 'const ');
source += '\nreturn {' + exported.join(',') + '};\n';

const has = (object, key) =>
    object != null && Object.prototype.hasOwnProperty.call(object, key);
const clone = value =>
    value === undefined ? null : JSON.parse(JSON.stringify(value));

const nxCalls = [];
const loadCalls = [];
const systemCalls = [];
const uciCalls = [];
const runCalls = [];
const ubusCalls = [];
const ubusStats = { connects: 0, disconnects: 0, live: 0, calls: [] };
const responses = scenario.nxResponses || {};

function ucodeRegex(expression) {
    if (!(expression instanceof RegExp)) return expression;
    const pattern = expression.source.replace(/\[\[:cntrl:\]\]/g, '[\\x00-\\x1f\\x7f]');
    return new RegExp(pattern, expression.flags);
}

const fsModule = {
    stdin: {
        read(mode) {
            return scenario.stdin === undefined ? '' : String(scenario.stdin);
        },
    },
    stdout: {
        write(value) {
            capturedOutput += String(value);
        },
    },
    readfile(path) {
        const files = scenario.fsFiles || {};
        if (has(files, String(path)))
            return files[String(path)];
        if (String(path) === '/dev/stdin')
            return scenario.stdin === undefined ? '' : String(scenario.stdin);
        return null;
    },
    stat(path) {
        const entry = (scenario.stat || {})[String(path)];
        return entry === undefined ? null : clone(entry);
    },
};

const hotspotModule = {
    snapshot(cursor) {
        return clone(scenario.snapshotResult);
    },
    set(cursor, enabled) {
        return clone(scenario.hotspotSetResult);
    },
    update(cursor, changes) {
        return clone(scenario.hotspotUpdateResult);
    },
    ufi_fields(cursor) {
        bridgeCalls.push({ op: 'fields' });
        return clone(scenario.hotspotFields);
    },
    ufi_action(cursor, form) {
        bridgeCalls.push({ op: 'action', form: clone(form) });
        return clone(scenario.hotspotActionResult);
    },
};

function responseIndex(method, path) {
    return method + ' ' + path;
}

function fakeNx(method, path, body) {
    const entry = clone(body);
    nxCalls.push({ method, path, body: entry });
    const key = responseIndex(method, path);
    let response = responses[key];
    if (Array.isArray(response)) {
        const queue = response.slice();
        response = queue.shift();
        responses[key] = queue.length ? queue : clone(response);
    }
    if (response && response.__throw === true) {
        throw new Error(String(response.message || 'backend failure'));
    }
    return clone(response);
}

function loadfile(path, options) {
    loadCalls.push([String(path), options || null]);
    if (scenario.nxLoadThrows) throw new Error('module unavailable');
    return function factory() {
        return fakeNx;
    };
}

function ucodeType(value) {
    if (value === null || value === undefined) return 'null';
    if (Array.isArray(value)) return 'array';
    if (typeof value === 'boolean') return 'bool';
    if (typeof value === 'string') return 'string';
    if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'double';
    if (typeof value === 'function') return 'function';
    return 'object';
}

function ucodeMatch(value, expression) {
    const re = ucodeRegex(expression);
    re.lastIndex = 0;
    const found = re.exec('' + value);
    return found ? Array.from(found) : null;
}

function ucodeInt(value, base) {
    if (typeof value === 'number') return Math.trunc(value);
    if (base !== undefined) {
        const parsed = parseInt('' + value, Number(base));
        return Number.isNaN(parsed) ? 0 : parsed;
    }
    const parsed = Number('' + value);
    return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
}

function ucodeSprintf(format, ...values) {
    let at = 0;
    return ('' + format).replace(/%([%Jsd])/g, (token, code) => {
        if (code === '%') return '%';
        const value = values[at++];
        if (code === 'J') return JSON.stringify(value === undefined ? null : value);
        if (code === 'd') return String(ucodeInt(value));
        return value == null ? '' : '' + value;
    });
}

const uciState = clone(scenario.uciState || {});
if (scenario.uciValues) {
    for (const key of Object.keys(scenario.uciValues)) {
        const parts = key.split('.');
        if (parts.length === 3) {
            const [pkg, section, option] = parts;
            uciState[pkg] = uciState[pkg] || {};
            uciState[pkg][section] = uciState[pkg][section] || {};
            uciState[pkg][section][option] = clone(scenario.uciValues[key]);
        }
    }
}

function makeCursor() {
    const foreach = scenario.uciForeach || {};
    return {
        foreach(packageName, sectionType, callback) {
            const key = packageName + '.' + sectionType;
            uciCalls.push({ op: 'foreach', key });
            if (has(foreach, key)) {
                for (const item of foreach[key]) callback(clone(item));
                return;
            }
            for (const [name, section] of Object.entries(uciState[packageName] || {})) {
                if (!section || typeof section !== 'object') continue;
                const type = section['.type'] || section.type;
                if (type === sectionType) callback({ ...clone(section), '.name': name, '.type': type });
            }
        },
        get_all(packageName, section) {
            const key = packageName + '.' + section;
            uciCalls.push({ op: 'get_all', key });
            const value = uciState[packageName] && uciState[packageName][section];
            return value && typeof value === 'object' ? clone(value) : null;
        },
        get(packageName, section, option) {
            const key = packageName + '.' + section + '.' + option;
            uciCalls.push({ op: 'get', key });
            if (has(scenario.uciValues || {}, key))
                return clone(scenario.uciValues[key]);
            const value = uciState[packageName] && uciState[packageName][section];
            return value && has(value, option) ? clone(value[option]) : null;
        },
        set(packageName, section, option, value) {
            uciCalls.push({ op: 'set', key: packageName + '.' + section + '.' + option,
                value: clone(value) });
            uciState[packageName] = uciState[packageName] || {};
            uciState[packageName][section] = uciState[packageName][section] || {};
            uciState[packageName][section][option] = clone(value);
            return true;
        },
        delete(packageName, section, option) {
            const key = packageName + '.' + section +
                (option === undefined ? '' : '.' + option);
            uciCalls.push({ op: 'delete', key });
            if (!uciState[packageName]) return true;
            if (option === undefined) delete uciState[packageName][section];
            else if (uciState[packageName][section])
                delete uciState[packageName][section][option];
            return true;
        },
        commit(packageName) {
            uciCalls.push({ op: 'commit', key: packageName });
            return scenario.uciCommitFails === true ? false : true;
        },
        revert(packageName) {
            uciCalls.push({ op: 'revert', key: packageName });
            return true;
        },
        changes(packageName) {
            uciCalls.push({ op: 'changes', key: packageName });
            return {};
        },
    };
}

const uciModule = { cursor: () => makeCursor() };

function ubusResponse(object, method) {
    if (scenario.failBusCalls === true || scenario.listFails === true && method === 'list')
        throw new Error('bus call failed');
    if (object === 'network.wireless' && method === 'status')
        return clone(scenario.runtime === undefined ? {
            radio0: { up: true, pending: false, interfaces: [{ section: 'default_radio0', ifname: 'wlan0' }] },
        } : scenario.runtime);
    if (method === 'get_status') {
        if (scenario.hostapdStatus !== undefined) return clone(scenario.hostapdStatus);
        return clone({
            status: scenario.apUp === false ? 'DISABLED' : 'ENABLED',
            channel: '36', freq: 5180,
        });
    }
    if (method === 'get_clients')
        return clone(scenario.hostapdClients === undefined ? { clients: {} } : scenario.hostapdClients);
    return {};
}

const ubusModule = {
    connect() {
        ubusStats.connects++;
        ubusStats.live++;
        let disconnected = false;
        const close = () => {
            if (disconnected) return;
            disconnected = true;
            ubusStats.disconnects++;
            ubusStats.live--;
        };
        return {
            disconnect: close,
            list() {
                ubusCalls.push({ op: 'list' });
                if (scenario.failBusCalls === true || scenario.listFails === true)
                    throw new Error('list failed');
                return clone(scenario.ubusList === undefined ? ['hostapd.wlan0'] : scenario.ubusList);
            },
            call(object, method, args) {
                ubusCalls.push({ object, method, args: clone(args) });
                ubusStats.calls.push([object, method]);
                return ubusResponse(object, method);
            },
        };
    },
};

function requireFake(name) {
    if (name === 'fs') return fsModule;
    if (name === 'ubus') return ubusModule;
    if (name === 'uci') return uciModule;
    throw new Error('unexpected module ' + name);
}

function runCallback(command) {
    runCalls.push(String(command));
    return scenario.runRc === undefined ? 0 : scenario.runRc;
}

const sandbox = {
    require: requireFake,
    ARGV: Array.isArray(scenario.argv) ? scenario.argv.map(value => String(value)) : [],
    loadfile,
    fs: fsModule,
    hotspot: hotspotModule,
    print(...values) {
        capturedOutput += values.map(value => value == null ? '' : '' + value).join(' ');
    },
    printf(...values) {
        const format = values.shift();
        if (values.length) {
            capturedOutput += ucodeSprintf(format, ...values);
        } else {
            capturedOutput += '' + format;
        }
    },
    type: ucodeType,
    length(value) {
        if (value == null) return 0;
        if (typeof value === 'string' || Array.isArray(value)) return value.length;
        if (typeof value === 'object') return Object.keys(value).length;
        return 0;
    },
    index(haystack, needle) {
        if (Array.isArray(haystack)) return haystack.indexOf(needle);
        return ('' + haystack).indexOf('' + needle);
    },
    trim(value) {
        return value == null ? '' : ('' + value).trim();
    },
    lc(value) {
        return value == null ? '' : ('' + value).toLowerCase();
    },
    uc(value) {
        return value == null ? '' : ('' + value).toUpperCase();
    },
    match: ucodeMatch,
    replace(value, expression, replacement) {
        return ('' + value).replace(ucodeRegex(expression), replacement);
    },
    split(value, separator) {
        if (separator === '') return ('' + value).split('');
        return ('' + value).split(separator);
    },
    substr(value, offset, count) {
        if (count === undefined) return ('' + value).slice(Number(offset));
        return ('' + value).slice(Number(offset), Number(offset) + Number(count));
    },
    ord(value, offset) {
        return ('' + value).charCodeAt(Number(offset));
    },
    chr(value) {
        return String.fromCharCode(Number(value));
    },
    int: ucodeInt,
    exists(object, key) {
        return has(object, key);
    },
    keys(object) {
        return object == null ? [] : Object.keys(object);
    },
    push(array, value) {
        array.push(value);
        return array.length;
    },
    map(array, callback) {
        return (array || []).map(callback);
    },
    filter(array, callback) {
        return (array || []).filter(callback);
    },
    join(separator, array) {
        return (array || []).join(separator);
    },
    json(text) {
        return JSON.parse(text);
    },
    getenv(name) {
        return (scenario.env || {})[String(name)] || null;
    },
    exit(code) {
        const error = new Error('exit ' + Number(code));
        error.exitCode = Number(code);
        throw error;
    },
    sprintf: ucodeSprintf,
    stat(path) {
        const entry = (scenario.stat || {})[String(path)];
        return entry === undefined ? null : clone(entry);
    },
    system(command) {
        systemCalls.push(String(command));
        return scenario.systemRc === undefined ? 0 : scenario.systemRc;
    },
};

const factory = vm.runInNewContext(
    '(function(){' + source + '})',
    vm.createContext(sandbox),
    { filename: scenario.filename || 'hotspot.uc' }
);
const moduleExports = factory();
const operation = scenario.operation || { name: 'config' };
const cursor = makeCursor();

function invoke() {
    if (operation.name === 'snapshot') return moduleExports.snapshot(cursor);
    if (operation.name === 'update') return moduleExports.update(cursor, scenario.changes);
    if (operation.name === 'config') return moduleExports.config(cursor);
    if (operation.name === 'set') {
        return moduleExports.set(
            cursor, operation.on, scenario.runtime || null,
            scenario.selected === undefined ? null : scenario.selected,
            scenario.device === undefined ? 'wlan0' : scenario.device,
            runCallback
        );
    }
    if (operation.name === 'status') {
        return moduleExports.status(
            cursor, scenario.runtime || null,
            scenario.selected === undefined ? null : scenario.selected,
            scenario.device === undefined ? 'wlan0' : scenario.device
        );
    }
    if (operation.name === 'runtime') return moduleExports.runtime(cursor);
    if (operation.name === 'ufi_fields') return moduleExports.ufi_fields(cursor);
    if (operation.name === 'ufi_action') return moduleExports.ufi_action(cursor, scenario.form);
    if (operation.name === 'kano_status') return moduleExports.kano_status(cursor);
    if (operation.name === 'kano_set')
        return moduleExports.kano_set(cursor, scenario.on);
    if (operation.name === 'kano_configure')
        return moduleExports.kano_configure(cursor, scenario.changes);
    throw new Error('unsupported harness operation ' + operation.name);
}

let result = null;
let failure = null;
if (scenario.rpc !== true) {
    try {
        result = invoke();
    } catch (error) {
        failure = error && error.message ? error.message : String(error);
    }
}
const reply = {
    result: failure === null ? clone(result) : null,
    failure,
    bridgeCalls,
    nxCalls,
    loadCalls,
    systemCalls,
    uciCalls,
    runCalls,
    ubusCalls,
    ubus: ubusStats,
    uciState: clone(uciState),
};
if (scenario.bridge === true || scenario.rpc === true) {
    try {
        reply.result = JSON.parse(capturedOutput);
        reply.failure = null;
        process.stdout.write(JSON.stringify(reply));
        process.exit(0);
    } catch (error) {
        reply.failure = error && error.message ? error.message : String(error);
    }
}
process.stdout.write(JSON.stringify(reply));
