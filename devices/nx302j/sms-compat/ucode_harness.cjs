'use strict';

// Offline execution harness for sms-compat/e5-sms.uc.
// It executes the repository source text as JavaScript with a small ucode
// compatibility runtime. This validates control flow and RPC data handling;
// it does not claim to validate the libucode parser or ABI.

const nodeFs = require('fs');
const request = JSON.parse(nodeFs.readFileSync(0, 'utf8'));

if (!request || typeof request.source !== 'string') {
	throw new Error('missing ucode source');
}

function own(object, key) {
	return object != null &&
		Object.prototype.hasOwnProperty.call(object, key);
}

function clone(value) {
	if (value === undefined) return null;
	return JSON.parse(JSON.stringify(value));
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

function ucodeMatch(value, expression) {
	if (!(expression instanceof RegExp)) {
		throw new TypeError('harness match expects a regular expression');
	}
	expression.lastIndex = 0;
	const found = expression.exec('' + value);
	if (!found) return null;
	const copy = Array.from(found);
	copy.index = found.index;
	copy.input = found.input;
	return copy;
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

function ucodeLength(value) {
	if (Array.isArray(value)) return value.length;
	if (typeof value === 'string') return Buffer.byteLength(value, 'utf8');
	if (value == null) return 0;
	return 0;
}

function ucodeOrd(value, offset) {
	const bytes = Buffer.from('' + value, 'utf8');
	const index = Number(offset);
	if (!Number.isInteger(index) || index < 0 || index >= bytes.length) {
		return -1;
	}
	return bytes[index];
}

function ucodeSubstr(value, offset, length) {
	const bytes = Buffer.from('' + value, 'utf8');
	let start = Number(offset);
	if (!Number.isFinite(start)) start = 0;
	if (start < 0) start = Math.max(bytes.length + start, 0);
	let end = bytes.length;
	if (length !== undefined) {
		const requested = Number(length);
		if (Number.isFinite(requested)) {
			end = Math.max(start + requested, start);
		}
	}
	return bytes.subarray(start, end).toString('utf8');
}

function ucodeIndex(haystack, needle) {
	if (Array.isArray(haystack)) return haystack.indexOf(needle);
	const hayBytes = Buffer.from('' + haystack, 'utf8');
	const needleBytes = Buffer.from('' + needle, 'utf8');
	return hayBytes.indexOf(needleBytes);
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
	return ('' + format).replace(/%([%Jsd])/g, (token, code) => {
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

function ucodeSort(array, callback) {
	if (!Array.isArray(array)) return array;
	array.sort(callback);
	return array;
}

function ucodePush(array, ...values) {
	for (const value of values) array.push(value);
	return array.length;
}

const calls = {
	connect: [],
	ubus: [],
	uloopProcess: [],
	system: [],
	popen: [],
	lsdir: [],
	readfile: [],
	lstat: [],
	access: [],
	print: [],
	warn: [],
};

const files = request.files || {};
const links = request.links || {};
const dirs = request.dirs || {};
const otherNodes = request.otherNodes || {};
const accessible = request.accessible || {};
const lsdirErrors = new Set(request.lsdirErrors || []);
const readErrors = new Set(request.readErrors || []);
const lstatErrors = new Set(request.lstatErrors || []);
const ubusThrows = new Set(request.ubusThrows || []);
const ubusQueue = {};
for (const [key, queue] of Object.entries(request.ubusQueue || {})) {
	ubusQueue[key] = Array.isArray(queue) ? queue.slice() : [];
}

const fsObject = {
	lsdir(path) {
		calls.lsdir.push(path);
		if (lsdirErrors.has(path)) throw new Error('lsdir failed');
		if (own(dirs, path)) return dirs[path].slice();
		return null;
	},
	readfile(path) {
		calls.readfile.push(path);
		if (readErrors.has(path)) throw new Error('read failed');
		if (own(files, path)) return String(files[path]);
		return null;
	},
	lstat(path) {
		calls.lstat.push(path);
		if (lstatErrors.has(path)) throw new Error('lstat failed');
		if (own(files, path)) {
			return {
				type: 'file',
				size: Buffer.byteLength(String(files[path]), 'utf8'),
			};
		}
		if (own(dirs, path)) return { type: 'dir', size: 0 };
		if (own(links, path)) {
			return { type: 'link', size: 0, target: links[path] };
		}
		if (own(otherNodes, path)) return { type: otherNodes[path], size: 0 };
		return null;
	},
	access(path, mode) {
		calls.access.push({ path, mode });
		return own(accessible, path) ? accessible[path] === true : false;
	},
};

const ubusObject = {
	connect(...args) {
		calls.connect.push(clone(args));
		if (request.connectThrows) throw new Error('connect failed');
		if (request.busAvailable === false) return null;
		return {
			call(object, method, args) {
				const key = object + '.' + method;
				calls.ubus.push({
					object,
					method,
					args: clone(args === undefined ? {} : args),
				});
				if (ubusThrows.has(key) || ubusThrows.has('*')) {
					throw new Error('ubus call failed');
				}
				if (own(ubusQueue, key) && ubusQueue[key].length > 0) {
					return clone(ubusQueue[key].shift());
				}
				if (own(request.ubus || {}, key)) {
					return clone(request.ubus[key]);
				}
				return null;
			},
		};
	},
};

const uloopObject = {
	process(program, argv, env, callback) {
		calls.uloopProcess.push({
			program,
			argv: Array.from(argv || []),
			env: env === undefined ? null : clone(env),
		});
		if (request.uloopProcessThrows) throw new Error('spawn failed');
		if (request.uloopProcessResult === null) return null;
		return { pid: 12345, program };
	},
};

function system(command) {
	calls.system.push('' + command);
	return 0;
}

function popen(command) {
	calls.popen.push('' + command);
	return null;
}

function print(value) {
	calls.print.push(value == null ? '' : '' + value);
}

function warn(value) {
	calls.warn.push(value == null ? '' : '' + value);
}

const parameterNames = [];
const parameterValues = [];

function bindImport(name, value) {
	if (!parameterNames.includes(name)) {
		parameterNames.push(name);
		parameterValues.push(value);
	}
}

let source = request.source;
const importPattern = /^\s*import\s+(.+?)\s+from\s+["']([^"']+)["'];?\s*$/;
source = source.replace(/^\s*import\b.*$/gm, (line) => {
	const match = importPattern.exec(line);
	if (!match) {
		throw new Error('unsupported ucode import: ' + line.trim());
	}
	const clause = match[1].trim();
	const moduleName = match[2];
	let target;
	if (moduleName === 'fs') target = fsObject;
	else if (moduleName === 'ubus') target = ubusObject;
	else if (moduleName === 'uloop') target = uloopObject;
	else throw new Error('unsupported ucode module: ' + moduleName);

	let namespace = /^\*\s+as\s+([A-Za-z_$][A-Za-z0-9_$]*)$/.exec(clause);
	if (namespace) {
		bindImport(namespace[1], target);
		return '';
	}
	let named = /^\{\s*([\s\S]*?)\s*\}$/.exec(clause);
	if (named) {
		for (const item of named[1].split(',')) {
			const trimmed = item.trim();
			if (!trimmed) continue;
			const alias = /^([A-Za-z_$][A-Za-z0-9_$]*)(?:\s+as\s+([A-Za-z_$][A-Za-z0-9_$]*))?$/.exec(trimmed);
			if (!alias) {
				throw new Error('unsupported named import: ' + trimmed);
			}
			const imported = alias[1];
			const local = alias[2] || imported;
			if (!own(target, imported)) {
				throw new Error('missing import export: ' + imported);
			}
			bindImport(local, target[imported]);
		}
		return '';
	}
	throw new Error('unsupported import clause: ' + clause);
});

if (/^\s*(?:import|export)\b/m.test(source)) {
	throw new Error('unresolved module syntax in harness');
}

const builtinNames = [
	'type', 'match', 'int', 'length', 'ord', 'substr', 'index', 'split',
	'trim', 'sprintf', 'sort', 'push', 'system', 'popen', 'print', 'warn',
];
const builtinValues = [
	ucodeType, ucodeMatch, ucodeInt, ucodeLength, ucodeOrd, ucodeSubstr,
	ucodeIndex, ucodeSplit, ucodeTrim, ucodeSprintf, ucodeSort, ucodePush,
	system, popen, print, warn,
];

let output;
const start = Date.now();
try {
	const run = new Function(
		...parameterNames,
		...builtinNames,
		source,
	);
	const plugin = run(
		...parameterValues,
		...builtinValues,
	);
	const object = plugin && plugin['e5-sms'];
	if (!object || typeof object !== 'object') {
		throw new Error('source did not return the e5-sms rpcd object');
	}

	if (request.action === 'inspect' || !request.action) {
		const schema = [];
		for (const name of Object.keys(object)) {
			const method = object[name];
			schema.push({
				name,
				hasCall: !!method && typeof method.call === 'function',
				hasArgs: !!method && own(method, 'args'),
				args: method && method.args !== undefined ? clone(method.args) : null,
				argKeys: method && method.args
					? Object.keys(method.args) : [],
			});
		}
		output = { ok: true, schema };
	}
	else if (request.action === 'call') {
		const method = object[request.method];
		if (!method || typeof method.call !== 'function') {
			throw new Error('unknown rpcd method: ' + request.method);
		}
		let req;
		if (own(request, 'req')) req = request.req;
		else if (own(request, 'args')) req = { args: request.args };
		else req = {};
		let thrown = null;
		let result = null;
		try {
			result = clone(method.call(clone(req)));
		}
		catch (error) {
			thrown = error && error.message ? '' + error.message : '' + error;
		}
		output = {
			ok: thrown === null,
			result,
			thrown,
			calls,
		};
	}
	else {
		throw new Error('unsupported harness action: ' + request.action);
	}
}
catch (error) {
	output = {
		ok: false,
		error: error && error.stack ? '' + error.stack : '' + error,
		calls,
	};
}

output.elapsedMs = Date.now() - start;
process.stdout.write(JSON.stringify(output));
