'use strict';

// Offline Node.js emulation for ufi-device.uc.
// It exercises the real ucode source against a temporary filesystem and
// mocked read-only ubus/df commands. It is not a libucode ABI validator.

const fs = require('node:fs');
const nodePath = require('node:path');
const vm = require('node:vm');

const args = process.argv.slice(2);
const sourcePath = args[0] || process.env.UFI_DEVICE_HARNESS_SOURCE
    || nodePath.join(__dirname, 'ufi-device.uc');
const scenarioText = args[1]
    ? fs.readFileSync(args[1], 'utf8')
    : (process.env.UFI_DEVICE_HARNESS_SCENARIO || '{}');
const scenario = JSON.parse(scenarioText);

const clone = value => value === undefined
    ? null
    : JSON.parse(JSON.stringify(value));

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

function regexOf(value) {
    return Object.prototype.toString.call(value) === '[object RegExp]';
}

function ucodeMatch(value, expression) {
    expression.lastIndex = 0;
    const found = expression.exec(String(value));
    return found ? Array.from(found) : null;
}

function ucodeReplace(value, expression, replacement) {
    if (regexOf(expression)) {
        expression.lastIndex = 0;
        return String(value).replace(expression, String(replacement));
    }
    return String(value).replace(String(expression), String(replacement));
}

function ucodeSplit(value, separator) {
    if (regexOf(separator)) {
        separator.lastIndex = 0;
        return String(value).split(separator);
    }
    return String(value).split(String(separator));
}

function ucodeSprintf(format, ...values) {
    let at = 0;
    return String(format).replace(/%(%|J|s|d|\.(\d+)f)/g, (token, code, precision) => {
        if (code === '%') return '%';
        const value = values[at++];
        if (code === 'J') return JSON.stringify(value === undefined ? null : value);
        if (code === 'd') return String(ucodeInt(value));
        if (/^\.\d+f$/.test(code)) {
            const number = Number(value);
            return Number.isFinite(number) ? number.toFixed(Number(precision)) : '0';
        }
        return value === null || value === undefined ? '' : String(value);
    });
}

function normalizePattern(pattern) {
    return String(pattern).replace(/\\/g, '/');
}

function joinVirtual(base, entry) {
    return base.endsWith('/') ? base + entry : base + '/' + entry;
}

function globFilesystem(pattern) {
    pattern = normalizePattern(pattern);
    let leading = '';
    if (/^[A-Za-z]:\//.test(pattern)) leading = pattern.slice(0, 3);
    else if (pattern.startsWith('/')) leading = '/';
    const rest = pattern.slice(leading.length).split('/').filter(Boolean);
    let current = [leading || '.'];

    for (const segment of rest) {
        const next = [];
        const wildcard = /[*?]/.test(segment);
        let expression = null;
        if (wildcard) {
            let escaped = segment
                .replace(/[.+^${}()|[\]\\]/g, '\\$&')
                .replace(/\*/g, '.*')
                .replace(/\?/g, '.');
            expression = new RegExp('^' + escaped + '$');
        }
        for (const base of current) {
            if (!wildcard) {
                const candidate = joinVirtual(base, segment);
                try {
                    if (fs.existsSync(candidate)) next.push(candidate);
                } catch (error) {
                    // Missing or inaccessible sysfs paths do not match.
                }
                continue;
            }
            let entries = [];
            try {
                entries = fs.readdirSync(base);
            } catch (error) {
                entries = [];
            }
            for (const entry of entries) {
                if (expression.test(entry)) next.push(joinVirtual(base, entry));
            }
        }
        current = next;
    }
    return current.filter(item => {
        try {
            return fs.existsSync(item);
        } catch (error) {
            return false;
        }
    }).sort();
}

const sandboxEnv = {};
for (const [key, value] of Object.entries(scenario.env || {})) {
    sandboxEnv[key] = String(value);
}
if (scenario.root !== undefined) sandboxEnv.UFI_DEVICE_ROOT = normalizePattern(scenario.root);
if (scenario.storagePath !== undefined) {
    sandboxEnv.UFI_DEVICE_STORAGE_PATH = normalizePattern(scenario.storagePath);
}

const commands = [];
const popenCalls = [];
const loadfileCalls = [];
const hotspotCalls = [];
const CONTROL_KEYS = [
    'stdout', 'exit', '__stdout', '__exit', '__readThrow', '__closeThrow',
    '__popenNull',
];

function isCommandControl(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    return CONTROL_KEYS.some(key => Object.prototype.hasOwnProperty.call(value, key));
}

function commandScenario(command) {
    const ubus = /^ubus -t 4 call ([A-Za-z0-9_.-]+) ([A-Za-z0-9_]+) '\{\}'$/.exec(command);
    if (ubus) {
        const key = ubus[1] + '.' + ubus[2];
        const sources = scenario.ubus || {};
        if (!Object.prototype.hasOwnProperty.call(sources, key)) {
            return { __exit: 127, __stdout: '' };
        }
        let entry = sources[key];
        if (isCommandControl(entry)) {
            return entry;
        }
        return { __exit: 0, __stdout: entry };
    }
    const deviceUsb = /^(.+?\/)?device-usb get$/.exec(command);
    if (deviceUsb) {
        const sources = scenario.ubus || {};
        if (!Object.prototype.hasOwnProperty.call(sources, 'device-usb.get')) {
            return { __exit: 127, __stdout: '' };
        }
        let entry = sources['device-usb.get'];
        if (isCommandControl(entry)) return entry;
        return { __exit: 0, __stdout: entry };
    }
    if (/^df -Pk /.test(command)) {
        const entry = scenario.df;
        if (typeof entry === 'string') return { __exit: 0, __stdout: entry };
        if (isCommandControl(entry)) return entry;
        return { __exit: 127, __stdout: '' };
    }
    return { __exit: 126, __stdout: '' };
}

function mockPopen(command, mode) {
    command = String(command);
    commands.push(command);
    popenCalls.push({ command, mode: String(mode) });
    const entry = commandScenario(command);
    if (scenario.popenFailure === true
        || (Array.isArray(scenario.popenFailureCommands)
            && scenario.popenFailureCommands.includes(command))
        || entry.__popenNull === true) {
        return null;
    }
    return {
        read(readMode) {
            if (entry.__readThrow === true) throw new Error('simulated read failure');
            const output = Object.prototype.hasOwnProperty.call(entry, '__stdout')
                ? entry.__stdout
                : entry.stdout;
            if (typeof output === 'string') return output;
            if (output === undefined || output === null) return '';
            return JSON.stringify(output);
        },
        close() {
            if (entry.__closeThrow === true) throw new Error('simulated close failure');
            if (Object.prototype.hasOwnProperty.call(entry, '__exit')) return entry.__exit;
            return entry.exit === undefined ? 0 : entry.exit;
        },
    };
}

const fsModule = {
    readfile(filePath) {
        const requested = normalizePattern(filePath);
        if (Array.isArray(scenario.unreadableFiles)
            && scenario.unreadableFiles.includes(requested)) {
            return null;
        }
        try {
            return fs.readFileSync(requested, 'utf8');
        } catch (error) {
            return null;
        }
    },
    glob(pattern) {
        return globFilesystem(pattern);
    },
    popen: mockPopen,
};

let capturedOutput = '';
const sandbox = {
    fs: fsModule,
    loadfile(filePath, options) {
        const requested = normalizePattern(filePath);
        loadfileCalls.push({
            path: requested,
            options: clone(options || {}),
        });
        if (scenario.loadfileFailure === true
            || !Object.prototype.hasOwnProperty.call(scenario, 'hotspotOwner')) {
            return null;
        }
        return function factory() {
            if (scenario.hotspotFactoryFailure === true) {
                throw new Error('simulated owner factory failure');
            }
            return function handler(method, path, body) {
                hotspotCalls.push({
                    method: String(method),
                    path: String(path),
                    body: clone(body || {}),
                });
                if (scenario.hotspotCallFailure === true) {
                    throw new Error('simulated owner snapshot failure');
                }
                if (method === 'GET' && path === '/snapshot') {
                    return clone(scenario.hotspotOwner);
                }
                return null;
            };
        };
    },
    print(...values) {
        capturedOutput += values
            .map(value => value === null || value === undefined ? '' : String(value))
            .join(' ');
    },
    printf(format, ...values) {
        capturedOutput += ucodeSprintf(format, ...values);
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
    replace: ucodeReplace,
    split: ucodeSplit,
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
    json(value) {
        return JSON.parse(String(value));
    },
    getenv(name) {
        return Object.prototype.hasOwnProperty.call(sandboxEnv, String(name))
            ? sandboxEnv[String(name)]
            : null;
    },
    exists(object, key) {
        return object !== null && object !== undefined
            && Object.prototype.hasOwnProperty.call(object, String(key));
    },
    keys(object) {
        return object === null || object === undefined ? [] : Object.keys(object);
    },
    push(array, value) {
        array.push(value);
        return array.length;
    },
};

let executionError = null;
const original = fs.readFileSync(sourcePath, 'utf8')
    .replace(/^#![^\n]*\n?/, '')
    .replace(/^\s*import\s+[^;\n]+;?\s*$/gm, '');

try {
    vm.runInNewContext(original, vm.createContext(sandbox), {
        filename: sourcePath,
    });
} catch (error) {
    executionError = error && error.stack ? error.stack : String(error);
}

const traceFile = scenario.traceFile;
if (traceFile) {
    let parsed = null;
    let parseFailure = null;
    try {
        parsed = JSON.parse(capturedOutput);
    } catch (error) {
        parseFailure = error && error.message ? error.message : String(error);
    }
    fs.writeFileSync(String(traceFile), JSON.stringify({
        result: parsed,
        parseFailure,
        raw: capturedOutput,
        commands,
        popenCalls,
        loadfileCalls,
        hotspotCalls,
        executionError,
    }), 'utf8');
}

if (executionError) {
    process.stderr.write(executionError + '\n');
    process.exit(1);
}
process.stdout.write(capturedOutput);
