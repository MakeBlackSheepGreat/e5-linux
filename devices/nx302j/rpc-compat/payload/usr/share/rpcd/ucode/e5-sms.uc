// NX302J_E5_SMS_COMPAT_V2: standard e5-sms rpcd object backed by NX302J
// local SMS pools and the existing mu300dash RPC service.  SIM switching
// uses the board's confirmed sim_set workflow and keeps the upstream
// e5-sim helper as a fallback for roots that still provide it.
'use strict';

import * as fs from 'fs';
import { connect } from 'ubus';
import * as uloop from 'uloop';

const DASH_OBJECT = 'mu300dash';
const E5_SIM = '/usr/sbin/e5-sim';
const POOL0_DIR = '/etc/mu300/sms/msg';
const POOL1_DIR = '/etc/mu300/sms/sim1/msg';
const MAX_RAW_ID = 1073741823;
const MAX_COMPOSITE_ID = 2147483647;
const MAX_TEXT_CHARS = 480;
const BACKGROUND_CHILDREN = {};
let backgroundChildId = 0;

const POOLS = [
	{ card: 0, dir: POOL0_DIR },
	{ card: 1, dir: POOL1_DIR }
];

const STATUS_VALUES = [ 'read', 'unread', 'sent' ];
const HISTORY_KINDS = [ 'sms', 'call', 'power', 'test' ];
const HISTORY_RESULTS = [
	'sent',
	'disabled',
	'self_forward_blocked',
	'message_too_long',
	'storage_failed',
	'source_unavailable',
	'power_unavailable',
	'invalid_config',
	'invalid_forward_config',
	'invalid_destination',
	'delivery_failed',
	'smtp_auth_failed',
	'service_rejected',
	'service_answer_missing'
];
const FORWARD_ERRORS = [
	'disabled',
	'forward_busy',
	'forward_test_wait',
	'invalid_config',
	'storage_failed',
	'forward_storage_failed',
	'forward_unavailable'
];
const SWITCH_ERROR_TEXTS = [
	'Invalid SIM switch request',
	'Select a valid SIM slot',
	'Confirm the data SIM switch',
	'Cannot read the current data SIM',
	'Data SIM changed; refresh before switching',
	'SIM backend unavailable',
	'Data SIM switch failed',
	'Invalid SIM switch response',
	'Invalid SIM switch job',
	'Unable to read SIM switch status',
	'SIM switch failed',
	'adapter unavailable'
];

function whole(s, re) {
	let m = match(s, re);
	return m && m[0] === '' + s ? m : null;
}

function fail(error) {
	return { ok: false, error: error };
}

function inList(value, list) {
	for (let i = 0; i < length(list); i++)
		if (list[i] === value) return true;
	return false;
}

function allowedKeys(obj, allowed) {
	for (let k in obj)
		if (!inList(k, allowed)) return false;
	return true;
}

function requestArgs(req) {
	let args = req && req.args != null ? req.args : {};
	if (type(args) != 'object') return null;
	return args;
}

function guard(fn) {
	return function(req) {
		try {
			return fn(req || {});
		}
		catch (e) {
			return fail('internal error');
		}
	};
}

function isIntValue(value) {
	return type(value) == 'int' ||
		(type(value) == 'double' && int(value) == value);
}

function pad2(n) {
	return n < 10 ? '0' + n : '' + n;
}

function pad4(n) {
	let s = '' + n;
	while (length(s) < 4) s = '0' + s;
	return s;
}

function leapYear(year) {
	return year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
}

function validDateTime(year, month, day, hour, minute, second) {
	if (month < 1 || month > 12 || day < 1 ||
	    hour < 0 || hour > 23 || minute < 0 || minute > 59 ||
	    second < 0 || second > 59)
		return false;
	let days = [ 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31 ];
	let limit = days[month - 1];
	if (month == 2 && leapYear(year)) limit = 29;
	return day <= limit;
}

function normalizeIsoTime(value) {
	let m = whole(value,
		/^([0-9]{4})-([0-9]{2})-([0-9]{2})[ T]([0-9]{2}):([0-9]{2}):([0-9]{2})(Z|[+-][0-9]{2}:?[0-9]{2})?$/);
	if (!m) return null;
	let year = int(m[1]);
	let month = int(m[2]);
	let day = int(m[3]);
	let hour = int(m[4]);
	let minute = int(m[5]);
	let second = int(m[6]);
	if (year < 1970 || year > 9999 ||
	    !validDateTime(year, month, day, hour, minute, second))
		return null;
	let zone = '';
	if (m[7] != null && m[7] != '') {
		let rawZone = m[7];
		if (rawZone == 'Z') {
			zone = '+00:00';
		}
		else {
			let sign = substr(rawZone, 0, 1);
			let zoneHour;
			let zoneMinute;
			if (length(rawZone) == 6) {
				zoneHour = int(substr(rawZone, 1, 2));
				zoneMinute = int(substr(rawZone, 4, 2));
			}
			else if (length(rawZone) == 5) {
				zoneHour = int(substr(rawZone, 1, 2));
				zoneMinute = int(substr(rawZone, 3, 2));
			}
			else {
				return null;
			}
			if (zoneHour > 14 || zoneMinute > 59 ||
			    zoneHour * 60 + zoneMinute > 840)
				return null;
			zone = sign + pad2(zoneHour) + ':' + pad2(zoneMinute);
		}
	}
	return pad4(year) + '-' + pad2(month) + '-' + pad2(day) + 'T' +
		pad2(hour) + ':' + pad2(minute) + ':' + pad2(second) + zone;
}

function normalizeTextTime(value) {
	let m = whole(value,
		/^([0-9]{2})\/([0-9]{2})\/([0-9]{2}),([0-9]{2}):([0-9]{2}):([0-9]{2})([+-][0-9]{2})?$/);
	if (!m) return null;
	let year = 2000 + int(m[1]);
	let month = int(m[2]);
	let day = int(m[3]);
	let hour = int(m[4]);
	let minute = int(m[5]);
	let second = int(m[6]);
	if (!validDateTime(year, month, day, hour, minute, second))
		return null;
	let zone = '';
	if (m[7] != null && m[7] != '') {
		let sign = substr(m[7], 0, 1);
		let quarters = int(substr(m[7], 1, 2));
		if (quarters > 56) return null;
		let total = quarters * 15;
		zone = sign + pad2(int(total / 60)) + ':' + pad2(total % 60);
	}
	return pad4(year) + '-' + pad2(month) + '-' + pad2(day) + 'T' +
		pad2(hour) + ':' + pad2(minute) + ':' + pad2(second) + zone;
}

function normalizeScts(value) {
	let normalized = normalizeIsoTime(value);
	if (normalized != null) return normalized;
	return normalizeTextTime(value);
}

function parseRecord(content, rawId, card) {
	let separator = index(content, '\n\n');
	let separatorLength = 2;
	let crlf = index(content, '\r\n\r\n');
	if (crlf >= 0 && (separator < 0 || crlf < separator)) {
		separator = crlf;
		separatorLength = 4;
	}
	if (separator < 0) return null;

	let head = substr(content, 0, separator);
	let body = substr(content, separator + separatorLength);
	if (length(body) > 0 && substr(body, length(body) - 1, 1) == '\n')
		body = substr(body, 0, length(body) - 1);

	let headers = {};
	let lines = split(head, '\n');
	for (let i = 0; i < length(lines); i++) {
		let line = lines[i];
		if (length(line) > 0 &&
		    substr(line, length(line) - 1, 1) == '\r')
			line = substr(line, 0, length(line) - 1);
		if (line == '') return null;
		let colon = index(line, ':');
		if (colon <= 0) return null;
		let key = trim(substr(line, 0, colon));
		let value = trim(substr(line, colon + 1));
		if (!whole(key, /^[a-z][a-z_]*$/)) return null;
		if (key == 'dir' || key == 'status' || key == 'from' ||
		    key == 'to' || key == 'scts') {
			if (key in headers) return null;
			headers[key] = value;
		}
	}

	let direction = headers.dir;
	let status = headers.status;
	let peer;
	if (direction == 'mt') {
		if (status != 'read' && status != 'unread') return null;
		peer = headers.from;
	}
	else if (direction == 'mo') {
		if (status != 'sent') return null;
		peer = headers.to;
	}
	else {
		return null;
	}
	if (peer == null || peer == '') return null;
	if (!inList(status, STATUS_VALUES)) return null;

	let timestamp = normalizeScts(headers.scts ?? '');
	if (timestamp == null) return null;

	return {
		id: rawId * 2 + card,
		card: card,
		sim: card == 1 ? 'SIM2' : 'SIM1',
		number: peer,
		text: body,
		time: timestamp,
		state: status,
		direction: direction == 'mt' ? 'in' : 'out',
		unread: status == 'unread'
	};
}

function readPool(card, directory) {
	let result = [];
	let names;
	try {
		names = fs.lsdir(directory);
	}
	catch (e) {
		names = null;
	}
	if (type(names) != 'array') return result;

	for (let i = 0; i < length(names); i++) {
		let name = '' + names[i];
		if (length(name) > 10 || !whole(name, /^[0-9]+$/)) continue;
		let rawId = int(name);
		if (rawId < 1 || rawId > MAX_RAW_ID) continue;
		let path = directory + '/' + name;
		let info;
		try {
			info = fs.lstat(path);
		}
		catch (e) {
			info = null;
		}
		if (info == null || type(info) != 'object' ||
		    info.type != 'file')
			continue;
		let content;
		try {
			content = fs.readfile(path);
		}
		catch (e) {
			content = null;
		}
		if (type(content) != 'string') continue;
		let message = parseRecord(content, rawId, card);
		if (message != null) push(result, message);
	}
	return result;
}

function connectBus() {
	try {
		return connect(null, 2);
	}
	catch (e) {
		return null;
	}
}

function callDash(bus, method, args) {
	if (bus == null) return null;
	try {
		let reply = bus.call(DASH_OBJECT, method, args);
		if (reply != null && type(reply) == 'object') return reply;
		return null;
	}
	catch (e) {
		return null;
	}
}

function replyOk(reply) {
	return reply != null && (reply.ok === 1 || reply.ok === true);
}

function cardFromValue(value) {
	if (type(value) == 'int' && (value == 0 || value == 1)) return value;
	if (type(value) == 'string' && (value == '0' || value == '1'))
		return int(value);
	return null;
}

function simInfo() {
	let card = 0;
	let reply = callDash(connectBus(), 'data_sim_get', {});
	if (replyOk(reply)) {
		let selected = cardFromValue(reply.actual_sim);
		if (selected == null) selected = cardFromValue(reply.saved_sim);
		if (selected != null) card = selected;
	}
	return {
		card: card,
		name: card == 1 ? 'SIM2' : 'SIM1',
		operator: null,
		state: null
	};
}

function listMessages(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [])) return fail('bad request');
	let messages = [];
	for (let i = 0; i < length(POOLS); i++) {
		let part = readPool(POOLS[i].card, POOLS[i].dir);
		for (let j = 0; j < length(part); j++)
			push(messages, part[j]);
	}
	messages = sort(messages, function(a, b) {
		if (a.time == b.time) return b.id - a.id;
		return a.time < b.time ? 1 : -1;
	});
	return {
		messages: messages,
		sim: simInfo(),
		dual_sim: true,
		slots: {},
		updated: null
	};
}

function getSim(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [])) return fail('bad request');
	return simInfo();
}

function utf8Chars(value) {
	let count = 0;
	let total = length(value);
	let i = 0;
	while (i < total) {
		let byte = ord(value, i);
		if (byte < 0x80) i += 1;
		else if (byte < 0xE0) i += 2;
		else if (byte < 0xF0) i += 3;
		else i += 4;
		count += 1;
	}
	return count;
}

function safeSwitchError(reply, fallback) {
	let error = reply != null && type(reply.error) == 'string'
		? reply.error : '';
	if (inList(error, SWITCH_ERROR_TEXTS)) return error;
	if (whole(error, /^[a-z][a-z0-9_]{1,63}$/) != null) return error;
	return fallback;
}

function switchMethodUnavailable(reply) {
	if (reply == null) return true;
	if (replyOk(reply)) return false;
	return reply.error == 'no such method' ||
		reply.error == 'Unknown operation' ||
		reply.error == 'unknown op';
}

function switchReply(reply) {
	if (!replyOk(reply))
		return fail(safeSwitchError(reply, 'SIM switch unavailable'));
	let out = { ok: true };
	if (reply.state == 'done' || reply.state == 'running')
		out.state = reply.state;
	let target = cardFromValue(reply.target);
	if (target != null) out.card = target;
	if (type(reply.id) == 'string' &&
	    whole(reply.id, /^[a-f0-9]{32}$/) != null)
		out.id = reply.id;
	return out;
}

function switchViaDash(card) {
	let bus = connectBus();
	if (bus == null) return { unavailable: true };
	let currentReply = callDash(bus, 'data_sim_get', {});
	if (switchMethodUnavailable(currentReply)) return { unavailable: true };
	if (!replyOk(currentReply))
		return { reply: fail(safeSwitchError(
			currentReply, 'SIM switch unavailable'
		)) };
	let current = cardFromValue(currentReply.actual_sim);
	if (current == null) current = cardFromValue(currentReply.saved_sim);
	if (current == null)
		return { reply: fail('current SIM unavailable') };
	let reply = callDash(bus, 'sim_set', {
		slot: '' + card,
		current: '' + current,
		confirm: true
	});
	if (switchMethodUnavailable(reply)) return { unavailable: true };
	return { reply: switchReply(reply) };
}

function switchViaE5Sim(card) {
	let accessible;
	try {
		accessible = fs.access(E5_SIM, 'x');
	}
	catch (e) {
		accessible = false;
	}
	if (accessible !== true) return fail('SIM switch unavailable');
	try {
		backgroundChildId += 1;
		let childKey = 'switch-' + backgroundChildId;
		let child = uloop.process(E5_SIM, [ '' + card ], null,
			function(code) {
				BACKGROUND_CHILDREN[childKey] = null;
			});
		if (child == null) return fail('SIM switch unavailable');
		BACKGROUND_CHILDREN[childKey] = child;
	}
	catch (e) {
		return fail('SIM switch unavailable');
	}
	return { ok: true };
}

function switchCard(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [ 'card' ]) ||
	    !('card' in args))
		return fail('bad request');
	let card = args.card;
	if (type(card) != 'int' || (card != 0 && card != 1))
		return fail('bad card');
	let routed = switchViaDash(card);
	if (!routed.unavailable) return routed.reply;
	return switchViaE5Sim(card);
}

function sendSms(req) {
	let args = requestArgs(req);
	if (args == null ||
	    !allowedKeys(args, [ 'number', 'text', 'card' ]))
		return fail('bad request');
	let number = '';
	if ('number' in args) {
		if (type(args.number) != 'string') return fail('bad request');
		number = args.number;
	}
	let text = '';
	if ('text' in args) {
		if (type(args.text) != 'string') return fail('bad request');
		text = args.text;
	}
	let cardText = '';
	if ('card' in args) {
		if (type(args.card) != 'string') return fail('bad card');
		cardText = args.card;
	}
	if (text == '') return fail('no text');
	if (!whole(number, /^\+?[0-9]{1,20}$/)) return fail('bad number');
	if (utf8Chars(text) > MAX_TEXT_CHARS) return fail('text too long');
	if (cardText != '' && cardText != '0' && cardText != '1')
		return fail('bad card');

	let card;
	if (cardText == '') {
		card = simInfo().card;
	}
	else {
		card = int(cardText);
	}

	let bus = connectBus();
	if (bus == null) return fail('send unavailable');
	let payload = {
		num: number,
		text: text,
		card: '' + card,
		slot: '' + card
	};
	let reply = callDash(bus, 'sms_send', payload);
	if (reply == null) return fail('send unavailable');
	if (!replyOk(reply)) {
		if (reply.busy === 1 || reply.busy === true) return fail('busy');
		return fail('send failed');
	}

	let out = {
		ok: true,
		card: card,
		sim: card == 1 ? 'SIM2' : 'SIM1'
	};
	if ('id' in reply) {
		if ((type(reply.id) == 'int' && reply.id >= 0) ||
		    (type(reply.id) == 'string' &&
		     whole(reply.id, /^[A-Za-z0-9._:-]{1,64}$/) != null))
			out.id = reply.id;
	}
	if ('sim' in reply && (reply.sim == 'SIM1' || reply.sim == 'SIM2'))
		out.sim = reply.sim;
	if ('card' in reply && isIntValue(reply.card) &&
	    (reply.card == 0 || reply.card == 1))
		out.card = int(reply.card);
	if ('parts' in reply && isIntValue(reply.parts) &&
	    reply.parts >= 0)
		out.parts = int(reply.parts);
	return out;
}

function deleteSms(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [ 'id' ]) ||
	    !('id' in args))
		return fail('bad request');
	let id = args.id;
	if (type(id) != 'int' || id < 2 || id > MAX_COMPOSITE_ID)
		return fail('bad id');
	let rawId = int(id / 2);
	let card = id % 2;
	let payload = {
		id: '' + rawId,
		sim: '0',
		slot: '' + card
	};
	let reply = callDash(connectBus(), 'sms_delete', payload);
	if (reply == null) return fail('delete unavailable');
	if (replyOk(reply)) return { ok: true };
	let error = reply.error;
	if (error == 'bad id') return fail('bad id');
	if (type(error) == 'string' &&
	    whole(error, /^no message [0-9]+$/) != null)
		return fail('not found');
	return fail('delete failed');
}

function forwardError(reply) {
	let error = reply != null && type(reply.error) == 'string'
		? reply.error : '';
	if (inList(error, FORWARD_ERRORS)) return error;
	return 'forward_failed';
}

function forwardTest(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [ 'card' ]) ||
	    !('card' in args))
		return fail('bad request');
	let card = args.card;
	if (type(card) != 'int' || (card != 0 && card != 1))
		return fail('bad card');

	let bus = connectBus();
	if (bus == null) return fail('forward_unavailable');
	let status = callDash(bus, 'forward_status', { profile: 'shared' });
	let profile = 'shared';
	if (status != null && status.mode == 'per_sim')
		profile = card == 1 ? 'sim1' : 'sim0';
	let reply = callDash(bus, 'forward_test', { profile: profile });
	if (reply == null) return fail('forward_unavailable');
	if (!replyOk(reply)) return fail(forwardError(reply));
	let started = reply.started === true || reply.started === 1;
	return { ok: true, started: started };
}

function appendHistory(entries, reply, fallbackCard) {
	if (reply == null || type(reply.status) != 'object') return;
	let history = reply.status.history;
	if (type(history) != 'array') return;
	for (let i = 0; i < length(history); i++) {
		let item = history[i];
		if (item == null || type(item) != 'object') continue;
		if (!inList(item.kind, HISTORY_KINDS) ||
		    !inList(item.result, HISTORY_RESULTS))
			continue;
		if (!isIntValue(item.time) || item.time < 0) continue;
		let card = null;
		if (isIntValue(item.slot) && (item.slot == 0 || item.slot == 1))
			card = int(item.slot);
		else if (fallbackCard != null)
			card = fallbackCard;
		let code = 0;
		if (isIntValue(item.http_code) &&
		    item.http_code >= 0 && item.http_code <= 599)
			code = int(item.http_code);
		let ok = item.result == 'sent';
		push(entries, {
			time: int(item.time),
			card: card,
			sim: card == null ? null : (card == 1 ? 'SIM2' : 'SIM1'),
			test: item.kind == 'test',
			ok: ok,
			code: code,
			error: ok ? null : item.result,
			_seq: length(entries)
		});
	}
}

function forwardLog(req) {
	let args = requestArgs(req);
	if (args == null || !allowedKeys(args, [])) return fail('bad request');
	let bus = connectBus();
	if (bus == null) return { log: [] };
	let probe = callDash(bus, 'forward_status', { profile: 'shared' });
	if (probe == null) return { log: [] };

	let entries = [];
	if (probe.mode == 'per_sim') {
		appendHistory(entries,
			callDash(bus, 'forward_status', { profile: 'sim0' }), 0);
		appendHistory(entries,
			callDash(bus, 'forward_status', { profile: 'sim1' }), 1);
	}
	else {
		appendHistory(entries, probe, null);
	}
	entries = sort(entries, function(a, b) {
		if (a.time == b.time) return a._seq - b._seq;
		return a.time > b.time ? -1 : 1;
	});

	let log = [];
	for (let i = 0; i < length(entries); i++) {
		let item = entries[i];
		push(log, {
			time: item.time,
			card: item.card,
			sim: item.sim,
			test: item.test,
			ok: item.ok,
			code: item.code,
			error: item.error
		});
	}
	return { log: log };
}

return {
	'e5-sms': {
		list: {
			call: guard(listMessages)
		},
		sim: {
			call: guard(getSim)
		},
		switch_card: {
			args: { card: 0 },
			call: guard(switchCard)
		},
		send: {
			args: { number: '', text: '', card: '' },
			call: guard(sendSms)
		},
		delete: {
			args: { id: 0 },
			call: guard(deleteSms)
		},
		forward_test: {
			args: { card: 0 },
			call: guard(forwardTest)
		},
		forward_log: {
			call: guard(forwardLog)
		}
	}
};
