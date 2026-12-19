'use strict';

// Offline logic harness for the small ucode programs embedded in
// patch-mu300dash.py. It executes the same source as JavaScript with a
// compatibility runtime for the ucode built-ins those programs use.
// This validates control flow, not the libucode parser or ABI.

const nodeFs = require('fs');

const request = JSON.parse(nodeFs.readFileSync(0, 'utf8'));
if (!request || typeof request.source !== 'string') {
    throw new Error('missing ucode source');
}

let source = request.source;
const stripImport = (pattern) => {
    source = source.replace(pattern, '');
};
stripImport(/^\s*import\s+\*\s+as\s+fs\s+from\s+["']fs["'];?\s*$/gm);
stripImport(/^\s*import\s+\{\s*cursor\s*\}\s+from\s+["']uci["'];?\s*$/gm);
if (/^\s*import\b/m.test(source)) {
    throw new Error('unsupported ucode import in harness');
}

const input = typeof request.input === 'string' ? request.input : '';
const env = request.env || {};
const files = request.files || {};
const dirs = new Set(request.dirs || []);
const uci = request.uci || {};

function own(object, key) {
    return Object.prototype.hasOwnProperty.call(object, key);
}

function ucodeType(value) {
    if (value === null || value === undefined) return 'null';
    if (Array.isArray(value)) return 'array';
    if (typeof value === 'boolean') return 'bool';
    if (typeof value === 'string') return 'string';
    if (typeof value === 'number') {
        return Number.isInteger(value) ? 'int' : 'double';
    }
    return 'object';
}

function ucodeJson(text) {
    return JSON.parse(text);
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

function ucodeSubstr(value, offset, length) {
    const text = '' + value;
    if (length === undefined) return text.slice(Number(offset));
    return text.slice(Number(offset), Number(offset) + Number(length));
}

function ucodeIndex(haystack, needle) {
    if (Array.isArray(haystack)) return haystack.indexOf(needle);
    return ('' + haystack).indexOf('' + needle);
}

function ucodeSplit(value, separator) {
    if (separator instanceof RegExp) return ('' + value).split(separator);
    if (separator === '') return ('' + value).split('');
    return ('' + value).split('' + separator);
}

function ucodeTrim(value) {
    return value == null ? '' : ('' + value).trim();
}

function ucodeSprintf(format, ...values) {
    let index = 0;
    return ('' + format).replace(/%([%Jsd])/g, (match, code) => {
        if (code === '%') return '%';
        const value = values[index++];
        if (code === 'J') {
            const encoded = JSON.stringify(value);
            return encoded === undefined ? 'null' : encoded;
        }
        if (code === 'd') return String(ucodeInt(value));
        return value == null ? '' : '' + value;
    });
}

class UcodeExit extends Error {
    constructor(code) {
        super('ucode exit');
        this.code = code;
    }
}

const fsObject = {
    readfile(path) {
        if (path === '/dev/stdin') return input;
        return own(files, path) ? String(files[path]) : null;
    },
    stat(path) {
        if (own(files, path)) {
            return {
                size: Buffer.byteLength(String(files[path]), 'utf8'),
                isFile: () => true,
                isDirectory: () => false,
            };
        }
        if (dirs.has(path)) {
            return { size: 0, isFile: () => false, isDirectory: () => true };
        }
        return null;
    },
    stdin: {
        read(mode) {
            if (mode === 'all' || mode === undefined) return input;
            const count = Number(mode);
            return Number.isFinite(count) ? input.slice(0, count) : input;
        },
    },
};

function cursor() {
    return {
        get(section, option, key) {
            const path = section + '.' + option + '.' + key;
            return own(uci, path) ? uci[path] : null;
        },
    };
}

function getenv(name) {
    return own(env, name) ? String(env[name]) : null;
}

let stdout = '';
function print(value) {
    stdout += value == null ? '' : '' + value;
}
function exit(code) {
    throw new UcodeExit(Number(code || 0));
}

let code = 0;
let error = null;
try {
    const run = new Function(
        'fs', 'cursor', 'json', 'type', 'match', 'int', 'substr', 'index',
        'split', 'trim', 'sprintf', 'print', 'exit', 'getenv',
        source,
    );
    run(
        fsObject, cursor, ucodeJson, ucodeType, ucodeMatch, ucodeInt,
        ucodeSubstr, ucodeIndex, ucodeSplit, ucodeTrim, ucodeSprintf,
        print, exit, getenv,
    );
} catch (failure) {
    if (failure instanceof UcodeExit) {
        code = failure.code;
    } else {
        code = 1;
        error = failure && failure.stack ? failure.stack : String(failure);
    }
}

process.stdout.write(JSON.stringify({ code, stdout, error }));
