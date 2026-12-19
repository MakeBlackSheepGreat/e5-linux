'use strict';

// Offline logic harness for nx_wireless_uci_bridge.uc. It covers data mapping
// and read-only behavior only; it does not replace the real libucode runtime.

const fs = require('node:fs');
const vm = require('node:vm');

const scenario = JSON.parse(fs.readFileSync(0, 'utf8'));
const original = String(scenario.source || '');
const exported = [];
for (const found of original.matchAll(/^export\s+function\s+([A-Za-z_$][A-Za-z0-9_$]*)/gm)) {
    exported.push(found[1]);
}
let source = original.replace(/^export\s+function\s+/gm, 'function ');
source += '\n({' + exported.join(',') + '});\n';

const has = (object, key) =>
    object != null && Object.prototype.hasOwnProperty.call(object, key);
const clone = value => value === undefined ? null : JSON.parse(JSON.stringify(value));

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
    expression.lastIndex = 0;
    const found = expression.exec('' + value);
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

const fsCalls = [];
const writeAttempts = [];
const files = scenario.files || {};
const existingPaths = new Set(scenario.exists || []);

function forbiddenOperation(name) {
    return function () {
        writeAttempts.push(name);
        throw new Error('forbidden filesystem operation: ' + name);
    };
}

const fsModule = {
    readfile(path) {
        fsCalls.push({ op: 'readfile', path: String(path) });
        return has(files, String(path)) ? files[String(path)] : null;
    },
    stat(path) {
        fsCalls.push({ op: 'stat', path: String(path) });
        return existingPaths.has(String(path)) ? {} : null;
    },
    writefile: forbiddenOperation('writefile'),
    mkdir: forbiddenOperation('mkdir'),
    unlink: forbiddenOperation('unlink'),
    rename: forbiddenOperation('rename'),
    chmod: forbiddenOperation('chmod'),
    popen: forbiddenOperation('popen'),
    open: forbiddenOperation('open')
};

const busCalls = [];
let connectCount = 0;
const ubusModule = {
    connect() {
        connectCount += 1;
        if (scenario.connectThrows) throw new Error('bus unavailable');
        return {
            call(object, method, args) {
                busCalls.push({
                    object: String(object),
                    method: String(method),
                    args: clone(args || {})
                });
                if (object === 'hostapd.wlan0' && method === 'get_status')
                    return clone(scenario.hostapdStatus);
                return null;
            }
        };
    }
};

function localRequire(name) {
    if (name === 'fs') return fsModule;
    if (name === 'ubus') return ubusModule;
    throw new Error('unsupported module in bridge: ' + name);
}

const sandbox = {
    require: localRequire,
    type: ucodeType,
    length(value) {
        if (value == null) return 0;
        if (typeof value === 'string' || Array.isArray(value)) return value.length;
        if (typeof value === 'object') return Object.keys(value).length;
        return 0;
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
    split(value, separator) {
        if (separator === '') return ('' + value).split('');
        return ('' + value).split(separator);
    },
    substr(value, offset, count) {
        if (count === undefined) return ('' + value).slice(Number(offset));
        return ('' + value).slice(Number(offset), Number(offset) + Number(count));
    },
    index(haystack, needle) {
        if (Array.isArray(haystack)) return haystack.indexOf(needle);
        return ('' + haystack).indexOf('' + needle);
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
    }
};

const api = vm.runInNewContext(source, sandbox, {
    filename: 'nx_wireless_uci_bridge.uc'
});
const projection = api.projection();
const wirelessStatus = api.wireless_status(projection);
const hotspotConfig = api.standard_hotspot_config(projection);

process.stdout.write(JSON.stringify({
    exports: exported,
    projection,
    wirelessStatus,
    hotspotConfig,
    busCalls,
    connectCount,
    fsCalls,
    writeAttempts
}));
