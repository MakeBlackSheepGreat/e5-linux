'use strict';

// Offline harness for payload/usr/share/rpcd/ucode/e5status.uc.
// It evaluates the actual ucode source as JavaScript with mocked fs, uci and
// mu300.dash.  It validates data flow and error branches without claiming
// libucode parser, rpcd, or hardware validation.

const nodeFs = require('node:fs');
const payload = JSON.parse(nodeFs.readFileSync(0, 'utf8'));
const has = (object, key) =>
	Object.prototype.hasOwnProperty.call(object, key);
const calls = { status: [], info: [], sms_head: [], readfile: [], stat: [] };
const fsMock = {
	readfile(path) {
		calls.readfile.push(path);
		return has(payload.files || {}, path) ? payload.files[path] : null;
	},
	stat(path) {
		calls.stat.push(path);
		return has(payload.stats || {}, path) ? payload.stats[path] : null;
	},
};
const cursor = () => ({
	get(file, section, option) {
		if (file !== 'unisoc_modem' || section !== 'main') return null;
		return has(payload.uci || {}, option) ? payload.uci[option] : null;
	},
});
const dash = {
	status(slot, cells) {
		calls.status.push([slot, cells]);
		return { info: 'status-info', slot, cells };
	},
	info(slot) {
		calls.info.push(slot);
		return { source: 'sysinfo', slot };
	},
	sms_head(slot) {
		calls.sms_head.push(slot);
		if (payload.smsHeadsThrow) throw new Error('sms_head failed');
		return has(payload.smsHeads || {}, slot)
			? payload.smsHeads[slot]
			: { error: 'missing fixture slot' };
	},
};
const trim = (value) => String(value == null ? '' : value).trim();
const split = (value, separator) => String(value).split(separator);
const match = (value, expression) => String(value).match(expression);
const length = (value) => (value == null ? 0 : value.length);
const int = (value) => Number.parseInt(value, 10);
const type = (value) => {
	if (Array.isArray(value)) return 'array';
	if (value === null) return 'null';
	return typeof value;
};

const body = payload.source.replace(/^\s*import\s+.*$/gm, '');
const plugin = new Function(
	'fs', 'cursor', 'dash', 'trim', 'split', 'match', 'length', 'int', 'type',
	body,
)(fsMock, cursor, dash, trim, split, match, length, int, type);
const api = plugin.e5status;
const results = (payload.invokes || []).map((item) => ({
	name: item.name,
	result: api[item.name].call({ args: item.args || {} }),
}));
process.stdout.write(JSON.stringify({ results, calls }));
