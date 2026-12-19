'use strict';

// Execute boot-default.uc with a small uloop/filesystem compatibility layer.
// This verifies the real deadline and gate branches without touching a device.

const vm = require('vm');
const nodeFs = require('fs');

const scenario = JSON.parse(nodeFs.readFileSync(0, 'utf8'));
if (!scenario || typeof scenario.source !== 'string')
	throw new Error('missing ucode source');

function valueType(value) {
	if (value === null || value === undefined)
		return 'null';
	if (Array.isArray(value))
		return 'array';
	if (typeof value === 'boolean')
		return 'bool';
	if (typeof value === 'string')
		return 'string';
	if (typeof value === 'number')
		return Number.isInteger(value) ? 'int' : 'double';
	return 'object';
}

class UcodeExit extends Error {
	constructor(code) {
		super('ucode exit');
		this.code = Number(code || 0);
	}
}

const files = scenario.files || {};
const stats = new Set(scenario.stats || Object.keys(files));
const warnings = [];
const timers = [];
const calls = [];
const processCodes = Array.isArray(scenario.process_codes) ?
	scenario.process_codes.slice() : [0];
let processIndex = 0;
let exitCode = 0;
let initialized = false;
let ended = false;
let error = null;

const fsObject = {
	readfile(path) {
		return Object.prototype.hasOwnProperty.call(files, path) ?
			String(files[path]) : null;
	},
	stat(path) {
		return stats.has(path) ? { type: 'file' } : null;
	}
};

const uloop = {
	init() {
		initialized = true;
	},
	timer(delay, callback) {
		timers.push({ delay: delay, callback: callback });
		return { cancel() {} };
	},
	process(command, args, env, callback) {
		calls.push({
			command: String(command),
			args: Array.from(args || []).map(String),
			env: env
		});
		const code = processCodes[Math.min(processIndex++, processCodes.length - 1)];
		if (callback)
			callback(code === undefined ? 0 : code);
		return { pid: 1234 };
	},
	run() {
		if (!timers.length)
			return;
		timers[0].callback();
	},
	end() {
		ended = true;
	}
};

function getenv(name) {
	const env = scenario.env || {};
	return Object.prototype.hasOwnProperty.call(env, name) ?
		String(env[name]) : null;
}

function ucodeReplace(value, pattern, replacement) {
	return String(value).replace(pattern, replacement);
}

function ucodeMatch(value, pattern) {
	return String(value).match(pattern);
}

function ucodeSplit(value, separator) {
	return String(value).split(separator);
}

function ucodeInt(value) {
	const number = Number(value);
	return Number.isFinite(number) ? Math.trunc(number) : 0;
}

function exit(code) {
	throw new UcodeExit(code);
}

let source = scenario.source.replace(/^#![^\n]*\n/, '');
source = source.replace(
	/^\s*import\s+\*\s+as\s+(?:fs|uloop)\s+from\s+["'](?:fs|uloop)["'];?\s*$/gm,
	''
);
if (/^\s*import\b/m.test(source))
	throw new Error('unsupported ucode import in boot harness');

try {
	const factory = vm.runInNewContext(
		'(function(fs, uloop, getenv, replace, type, max, int, match, split, warn, exit) {' +
		source + '\n})',
		{},
		{ filename: 'boot-default.uc' }
	);
	factory(
		fsObject,
		uloop,
		getenv,
		ucodeReplace,
		valueType,
		Math.max,
		ucodeInt,
		ucodeMatch,
		ucodeSplit,
		function(message) { warnings.push(String(message || '')); },
		exit
	);
} catch (failure) {
	if (failure instanceof UcodeExit) {
		exitCode = failure.code;
	} else {
		exitCode = 1;
		error = failure && failure.stack ? failure.stack : String(failure);
	}
}

process.stdout.write(JSON.stringify({
	exit_code: exitCode,
	error: error,
	initialized: initialized,
	ended: ended,
	timers: timers.map(function(timer) { return timer.delay; }),
	calls: calls,
	warnings: warnings
}));
