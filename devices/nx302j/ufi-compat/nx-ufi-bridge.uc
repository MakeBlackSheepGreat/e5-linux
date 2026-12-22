#!/usr/bin/ucode
// NX302J_UFI_COMPAT_BRIDGE_V1
'use strict';

import * as fs from 'fs';
import { cursor } from 'uci';
import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc';

const MAX_INPUT = 32768;
const FALLBACK_WRITE_ERROR = 'NX302J 热点操作失败';
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function fail(error) {
	print(sprintf('%J\n', { ok:false, error:error }));
}

function ok(data) {
	print(sprintf('%J\n', { ok:true, data:data }));
}

function whole(value, expression) {
	if (type(value) != 'string')
		return null;
	let matched = match(value, expression);
	return matched && matched[0] === value ? matched : null;
}

function encode_base64(text) {
	if (type(text) != 'string' || !length(text))
		return '';
	let output = '';
	for (let offset = 0; offset < length(text); offset += 3) {
		let a = ord(text, offset);
		let has_b = offset + 1 < length(text);
		let has_c = offset + 2 < length(text);
		let b = has_b ? ord(text, offset + 1) : 0;
		let c = has_c ? ord(text, offset + 2) : 0;
		output += substr(B64, a >> 2, 1);
		output += substr(B64, ((a & 3) << 4) | (b >> 4), 1);
		output += has_b ? substr(B64, ((b & 15) << 2) | (c >> 6), 1) : '=';
		output += has_c ? substr(B64, c & 63, 1) : '=';
	}
	return output;
}

function decode_base64(text) {
	if (!whole(text, /^([A-Za-z0-9+\/]{4})*([A-Za-z0-9+\/]{2}==|[A-Za-z0-9+\/]{3}=)?$/))
		return null;
	if (!length(text))
		return '';
	let output = '';
	for (let offset = 0; offset < length(text); offset += 4) {
		let a = index(B64, substr(text, offset, 1));
		let b = index(B64, substr(text, offset + 1, 1));
		let third = substr(text, offset + 2, 1);
		let fourth = substr(text, offset + 3, 1);
		if (a < 0 || b < 0)
			return null;
		output += chr((a << 2) | (b >> 4));
		if (third == '=') {
			if (fourth != '=' || offset + 4 != length(text))
				return null;
			continue;
		}
		let c = index(B64, third);
		if (c < 0)
			return null;
		output += chr(((b & 15) << 4) | (c >> 2));
		if (fourth == '=') {
			if (offset + 4 != length(text))
				return null;
			continue;
		}
		let d = index(B64, fourth);
		if (d < 0)
			return null;
		output += chr(((c & 3) << 6) | d);
	}
	return encode_base64(output) == text ? output : null;
}

function has_control(value) {
	for (let offset = 0; offset < length(value); offset++) {
		let code = ord(value, offset);
		if (code < 32 || code == 127)
			return true;
	}
	return false;
}

function safe_error(value, form, fallback) {
	if (type(value) != 'string')
		return fallback;
	let text = trim(value);
	if (!length(text) || length(text) > 200 || has_control(text))
		return fallback;
	if (type(form) == 'object' && form != null) {
		let encoded = form.Password;
		if (type(encoded) == 'string' && length(encoded)) {
			if (index(text, encoded) >= 0)
				return fallback;
			let decoded = decode_base64(encoded);
			if (type(decoded) == 'string' && length(decoded) && index(text, decoded) >= 0)
				return fallback;
		}
        let passphrase = form.passphrase;
        if (type(passphrase) == 'string' && length(passphrase) &&
            index(text, passphrase) >= 0)
            return fallback;
	}
	return text;
}

function fields() {
	let value = null;
	try {
		value = hotspot.ufi_fields(cursor());
	}
	catch (error) {
		value = null;
	}
	if (type(value) != 'object' || value == null ||
	    type(value.WiFiModuleSwitch) != 'string' ||
	    type(value.ResponseList) != 'array')
		return null;
	return value;
}

function action(form) {
	if (type(form) != 'object' || form == null || type(form) == 'array')
		return { ok:false, error:'热点操作参数无效' };
	let result = null;
	try {
		result = hotspot.ufi_action(cursor(), form);
	}
	catch (error) {
		result = null;
	}
	if (type(result) != 'object' || result == null)
		return { ok:false, error:FALLBACK_WRITE_ERROR };
	if (result.ok === true) {
		let data = { result:'success' };
		if (type(result.applied) == 'array')
			data.applied = result.applied;
		return { ok:true, data:data };
	}
	return {
		ok:false,
		error:safe_error(result.error, form, FALLBACK_WRITE_ERROR)
	};
}

function kano_status() {
    let value = null;
    try {
        value = hotspot.kano_status(cursor());
    }
    catch (error) {
        value = null;
    }
    if (type(value) != 'object' || value == null)
        return { ok:false, error:'NX302J 热点状态读取失败' };
    if (value.available !== true)
        return { ok:false, error:'NX302J 热点配置不可读' };
    return { ok:true, data:value };
}

function kano_set(on) {
    if (type(on) != 'bool')
        return { ok:false, error:'热点开关参数无效' };
    let result = null;
    try {
        result = hotspot.kano_set(cursor(), on);
    }
    catch (error) {
        result = null;
    }
    if (type(result) != 'object' || result == null)
        return { ok:false, error:FALLBACK_WRITE_ERROR };
    if (result.ok !== true)
        return {
            ok:false,
            error:safe_error(result.error, null, FALLBACK_WRITE_ERROR)
        };
    return {
        ok:true,
        data:{ result:'success', state:on ? 'enabled' : 'disabled', enabled:on }
    };
}

function kano_configure(changes) {
    if (type(changes) != 'object' || changes == null || type(changes) == 'array')
        return { ok:false, error:'热点配置参数无效' };
    let result = null;
    try {
        result = hotspot.kano_configure(cursor(), changes);
    }
    catch (error) {
        result = null;
    }
    if (type(result) != 'object' || result == null)
        return { ok:false, error:FALLBACK_WRITE_ERROR };
    if (result.ok !== true)
        return {
            ok:false,
            error:safe_error(result.error, changes, FALLBACK_WRITE_ERROR)
        };
    return {
        ok:true,
        data:{
            result:'success',
            changed:type(result.changed) == 'array' ? result.changed : [],
            restart:result.restart === true,
            country:type(result.country) == 'string' ? result.country : ''
        }
    };
}

function dispatch() {
	let raw = fs.stdin.read('all') ?? '';
	if (!length(raw) || length(raw) > MAX_INPUT || index(raw, '\u0000') >= 0) {
		fail('NX302J 热点兼容层收到无效请求');
		return;
	}
	let request;
	try { request = json(raw); }
	catch (e) { request = null; }
	if (type(request) != 'object' || request == null || type(request) == 'array') {
		fail('NX302J 热点兼容层收到无效请求');
		return;
	}
	if (request.op == 'fields') {
		let value = fields();
		if (value == null)
			fail('NX302J 热点状态读取失败');
		else
			ok(value);
		return;
	}
	if (request.op == 'action') {
		let result = action(request.form);
		if (result.ok === true)
			ok(result.data);
		else
			fail(result.error);
		return;
	}
    if (request.op == 'kano_status') {
        let result = kano_status();
        if (result.ok === true)
            ok(result.data);
        else
            fail(result.error);
        return;
    }
    if (request.op == 'kano_set') {
        let result = kano_set(request.enabled);
        if (result.ok === true)
            ok(result.data);
        else
            fail(result.error);
        return;
    }
    if (request.op == 'kano_configure') {
        let result = kano_configure(request.changes);
        if (result.ok === true)
            ok(result.data);
        else
            fail(result.error);
        return;
    }
	fail('NX302J 热点兼容层收到无效请求');
}

try {
	dispatch();
}
catch (e) {
	fail(FALLBACK_WRITE_ERROR);
}
