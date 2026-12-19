'use strict';

// Execute the ucode RPC source with a small compatibility runtime. This
// validates both branches used by rpcd `list` and `call` without borrowing a
// device runtime or touching misc.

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

function ucodeJson(text) {
	return JSON.parse(text);
}

function ucodeReplace(value, pattern, replacement) {
	return String(value).replace(pattern, replacement);
}

function ucodeIndex(value, needle) {
	if (Array.isArray(value))
		return value.indexOf(needle);
	return String(value).indexOf(String(needle));
}

function ucodeExists(object, key) {
	return object !== null && typeof object === 'object' &&
		Object.prototype.hasOwnProperty.call(object, key);
}

function ucodeLength(value) {
	if (Array.isArray(value) || typeof value === 'string')
		return value.length;
	if (value && typeof value === 'object')
		return Object.keys(value).length;
	return 0;
}

function ucodePrintf(format, ...values) {
	let cursor = 0;
	return String(format).replace(/%([%Jsd])/g, function(match, code) {
		if (code === '%')
			return '%';
		const value = values[cursor++];
		if (code === 'J') {
			const encoded = JSON.stringify(value);
			return encoded === undefined ? 'null' : encoded;
		}
		if (code === 'd')
			return String(parseInt(String(value), 10) || 0);
		return value == null ? '' : String(value);
	});
}

class UcodeExit extends Error {
	constructor(code) {
		super('ucode exit');
		this.code = Number(code || 0);
	}
}

let stdout = '';
let commands = [];
let responseIndex = 0;
const responses = Array.isArray(scenario.responses) ? scenario.responses : [{
	output: scenario.output || '',
	code: scenario.code === undefined ? 0 : scenario.code,
	nullProcess: scenario.popen_null === true
}];

const fsObject = {
	readfile(path) {
		if (path === '/dev/stdin')
			return scenario.input || '';
		if (!Object.prototype.hasOwnProperty.call(scenario.files || {}, path))
			return null;
		return String(scenario.files[path]);
	},
	popen(command) {
		commands.push(String(command));
		const response = responses[Math.min(responseIndex++, responses.length - 1)];
		if (response.nullProcess)
			return null;
		return {
			read() {
				return response.output || '';
			},
			close() {
				return response.code === undefined ? 0 : response.code;
			}
		};
	}
};

function getenv(name) {
	const env = scenario.env || {};
	return Object.prototype.hasOwnProperty.call(env, name) ?
		String(env[name]) : null;
}

function printf(format, ...values) {
	stdout += ucodePrintf(format, ...values);
}

function exit(code) {
	throw new UcodeExit(code);
}

let source = scenario.source.replace(/^#![^\n]*\n/, '');
source = source.replace(/^\s*import\s+\*\s+as\s+fs\s+from\s+["']fs["'];?\s*$/gm, '');
if (/^\s*import\b/m.test(source))
	throw new Error('unsupported ucode import in harness');

let code = 0;
let error = null;
try {
	const factory = vm.runInNewContext(
		'(function(fs, getenv, replace, type, json, index, exists, length, printf, exit, ARGV) {' +
		source + '\n})',
		{},
		{ filename: 'nxboot.uc' }
	);
	factory(
		fsObject,
		getenv,
		ucodeReplace,
		valueType,
		ucodeJson,
		ucodeIndex,
		ucodeExists,
		ucodeLength,
		printf,
		exit,
		scenario.argv || []
	);
} catch (failure) {
	if (failure instanceof UcodeExit) {
		code = failure.code;
	} else {
		code = 1;
		error = failure && failure.stack ? failure.stack : String(failure);
	}
}

process.stdout.write(JSON.stringify({ code, stdout, commands, error }));
