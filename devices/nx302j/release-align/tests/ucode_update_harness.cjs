'use strict';

const fs = require('fs');

const request = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = String(request.source).replace(
    /^const fs = require\(['"]fs['"]\);\s*$/m,
    '',
);
const scenario = request.scenario || {};
const files = scenario.files || {};
const dirs = new Set(scenario.dirs || []);
const calls = [];
let loadfileCalls = 0;

function ucodeJson(text) {
    return JSON.parse(text);
}

function ucodeType(value) {
    if (value === null || value === undefined) return 'null';
    if (Array.isArray(value)) return 'array';
    if (typeof value === 'boolean') return 'bool';
    if (typeof value === 'string') return 'string';
    if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'double';
    return 'object';
}

function ucodeMatch(value, expression) {
    expression.lastIndex = 0;
    const found = expression.exec(String(value));
    return found ? Array.from(found) : null;
}

function ucodeTrim(value) {
    return value == null ? '' : String(value).trim();
}

function ucodeIndex(haystack, needle) {
    if (Array.isArray(haystack)) return haystack.indexOf(needle);
    return String(haystack).indexOf(String(needle));
}

function stat(path) {
    if (Object.prototype.hasOwnProperty.call(files, path)) {
        return { size: Buffer.byteLength(String(files[path]), 'utf8') };
    }
    if (dirs.has(path)) return { size: 0 };
    return null;
}

const fsObject = {
    stat,
    readfile(path) {
        return Object.prototype.hasOwnProperty.call(files, path) ? String(files[path]) : null;
    },
    mkdir() { return false; },
    writefile() { return false; },
    unlink() { return false; },
    rmdir() { return false; },
};

const ctx = {
    read_trim(path) {
        if (!Object.prototype.hasOwnProperty.call(files, path)) return null;
        return String(files[path]).trim();
    },
    uci() {
        return {
            get(section, option, key) {
                const name = `${section}.${option}.${key}`;
                const uci = scenario.uci || {};
                return Object.prototype.hasOwnProperty.call(uci, name) ? uci[name] : null;
            },
        };
    },
    run() { return 1; },
};

const upstream = scenario.upstream || {};
const upstreamService = {
    state() {
        calls.push(['state']);
        if (upstream.stateThrows) throw new Error('state');
        return Object.assign({
            supported: true,
            component_error: null,
            current: '1.2.0',
            latest: null,
            available: false,
            incompatible: false,
            busy: false,
            checking: false,
            checked_at: 0,
            deferred: false,
            deferred_until: null,
            error: null,
            action: null,
            result: null,
            backup: false,
        }, upstream.state || {});
    },
    start(...args) {
        calls.push(['start', ...args]);
        if (upstream.startThrows) throw new Error('start');
        return Object.prototype.hasOwnProperty.call(upstream, 'startResult')
            ? upstream.startResult
            : null;
    },
    auto_check() {
        calls.push(['auto_check']);
        if (upstream.autoThrows) throw new Error('auto');
        return upstream.autoResult || upstreamService.state();
    },
    defer(...args) {
        calls.push(['defer', ...args]);
        if (upstream.deferThrows) throw new Error('defer');
        return Object.prototype.hasOwnProperty.call(upstream, 'deferResult')
            ? upstream.deferResult
            : null;
    },
};

function loadfile(path) {
    loadfileCalls += 1;
    if (upstream.loadThrows) throw new Error('load');
    if (path !== '/usr/share/e5-infoscreen/updates.upstream.uc') {
        throw new Error('unexpected loadfile path');
    }
    return function () {
        return function () {
            return upstreamService;
        };
    };
}

let result;
let error;
try {
    const factory = new Function(
        'fs', 'json', 'type', 'match', 'trim', 'index', 'clock', 'time', 'loadfile',
        source,
    )(
        fsObject, ucodeJson, ucodeType, ucodeMatch, ucodeTrim, ucodeIndex,
        () => [1700000000, 1], () => 1700000000, loadfile,
    );
    const service = factory(ctx);
    const action = request.action || { method: 'state', args: [] };
    result = service[action.method](...(action.args || []));
} catch (failure) {
    error = failure && failure.stack ? failure.stack : String(failure);
}

process.stdout.write(JSON.stringify({
    result: result === undefined ? null : result,
    error: error || null,
    loadfileCalls,
    upstreamCalls: calls,
}));
