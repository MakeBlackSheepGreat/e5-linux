#!/usr/bin/ucode
// NX302J_UFI_COMPAT_BRIDGE_V1
'use strict';

import * as fs from 'fs';

const OWNER = '/usr/libexec/unisoc-modem/hotspot-ufi.uc';
const MAX_INPUT = 32768;
const FALLBACK_WRITE_ERROR = 'NX302J 热点操作失败';
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const FORM_KEYS = {
	action:true,
	SSID:true,
	AuthMode:true,
	EncrypType:true,
	Password:true,
	ApMaxStationNumber:true,
	ApBroadcastDisabled:true,
	ApIsolate:true,
	ChipIndex:true,
	AccessPointIndex:true
};

let owner_loaded = false;
let owner = null;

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

function handler() {
	if (owner_loaded)
		return owner;
	owner_loaded = true;
	try {
		let factory = loadfile(OWNER, { raw_mode:true });
		owner = type(factory) == 'function' ? factory() : null;
	}
	catch (e) {
		owner = null;
	}
	return type(owner) == 'function' ? owner : null;
}

function call(method, path, body) {
	let fn = handler();
	if (fn == null)
		return null;
	try {
		let reply = fn(method, path, body ?? {});
		return type(reply) == 'object' && reply != null ? reply : null;
	}
	catch (e) {
		return null;
	}
}

function integer(value) {
	if (type(value) == 'int')
		return value;
	if (type(value) == 'double' && value == int(value))
		return int(value);
	if (type(value) == 'string' && whole(trim(value), /^[0-9]+$/))
		return int(value, 10);
	return null;
}

function channel_number(value) {
	let number = integer(value);
	return number != null && number > 0 ? number : null;
}

function band_name(wifi) {
	if (type(wifi.band) == 'string' && length(wifi.band))
		return wifi.band;
	let channel = channel_number(wifi.channel);
	if (channel == null)
		return null;
	return channel <= 14 ? '2G' : '5G';
}

function is_2g(wifi) {
	let band = band_name(wifi);
	if (type(band) == 'string' && length(band)) {
		if (match(band, /^(2g|2\.4g|24g|bg|g|b)$/i))
			return true;
		if (match(band, /^(5g|5ghz|a|ac|ax)$/i))
			return false;
	}
	let channel = channel_number(wifi.channel);
	return channel != null && channel <= 14;
}

function chip_index(wifi) {
	return is_2g(wifi) ? '0' : '1';
}

function current() {
	let reply = call('GET', '/snapshot', {});
	let wifi = reply?.wifi;
	if (type(wifi) != 'object' || wifi == null)
		return null;
	if (type(wifi.ssid) != 'string' || !length(wifi.ssid))
		return null;
	return wifi;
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

function printable_key(value) {
	if (type(value) != 'string' || length(value) < 8 || length(value) > 63)
		return false;
	if (trim(value) != value)
		return false;
	return whole(value, /^[ -~]+$/) != null;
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
	}
	return text;
}

function read_key() {
	let reply = call('GET', '/wifi-key', {});
	if (type(reply) == 'object' && reply != null &&
	    reply.available === true && type(reply.key) == 'string')
		return reply.key;
	return null;
}

function fields() {
	let live = current();
	if (live == null)
		return { WiFiModuleSwitch:'0', ResponseList:[] };
	let up = live.up === true;
	let secured = live.secured === true;
	let password = secured ? encode_base64(read_key() ?? '') : '';
	return {
		WiFiModuleSwitch:up ? '1' : '0',
		ResponseList:[{
			AccessPointSwitchStatus:up ? '1' : '0',
			AccessPointIndex:0,
			ChipIndex:chip_index(live),
			SSID:live.ssid,
			Password:password,
			AuthMode:secured ? 'WPA2PSK' : 'OPEN',
			ApMaxStationNumber:'8',
			ApBroadcastDisabled:live.hidden === true ? '1' : '0',
			ApIsolate:'0',
			QrImageUrl:'/linux/placeholder.svg'
		}]
	};
}

function switch_owner(on, form) {
	let reply = call('POST', '/wifi', { on:on });
	if (reply?.ok === true)
		return { ok:true, result:'success' };
	let fallback = on ? '热点开启未确认' : '热点关闭未确认';
	return { ok:false, error:safe_error(reply?.error, form, fallback) };
}

function validate_common(form) {
	for (let name in form)
		if (!exists(FORM_KEYS, name))
			return '包含不支持的热点字段';
	return null;
}

function apply_setting(id, value) {
	let reply = call('POST', '/settings/hotspot', { id:id, value:value });
	if (reply?.ok === true)
		return { ok:true };
	return { ok:false, reply:reply };
}

function configure(form) {
	let error = validate_common(form);
	if (error != null)
		return { ok:false, error:error };
	let live = current();
	if (live == null)
		return { ok:false, error:'No hotspot configured' };

	let ssid = form.SSID;
	if (type(ssid) != 'string' || !length(ssid) || length(ssid) > 32 ||
	    trim(ssid) != ssid || match(ssid, /[[:cntrl:]]/))
		return { ok:false, error:'热点名称无效' };

	let mode = form.AuthMode;
	let requested_secured = null;
	if (mode == 'OPEN')
		requested_secured = false;
	else if (mode == 'WPA2PSK' || mode == 'WPA2(AES)-PSK')
		requested_secured = true;
	if (requested_secured == null)
		return { ok:false, error:'热点认证方式无效' };
	let secured = live.secured === true;
	if (requested_secured != secured)
		return { ok:false, error:'热点认证方式切换不受支持' };

	if (exists(form, 'EncrypType') && form.EncrypType != null && form.EncrypType != '') {
		let enc = form.EncrypType;
		if (type(enc) != 'string' || (secured ? enc != 'CCMP' : enc != 'NONE'))
			return { ok:false, error:'热点加密方式不受支持' };
	}

	let password = null;
	let key_changed = false;
	if (secured) {
		let encoded = form.Password;
		if (type(encoded) != 'string' || !length(encoded))
			return { ok:false, error:'热点密码格式无效' };
		password = decode_base64(encoded);
		if (!printable_key(password))
			return { ok:false, error:'热点密码格式无效' };
		let active_key = read_key();
		key_changed = type(active_key) != 'string' || active_key != password;
	}
	else if (exists(form, 'Password') && form.Password != null && form.Password != '')
		return { ok:false, error:'开放热点不接受密码' };

	if (exists(form, 'ApMaxStationNumber') &&
	    form.ApMaxStationNumber != null && form.ApMaxStationNumber != '') {
		if (integer(form.ApMaxStationNumber) != 8)
			return { ok:false, error:'最大客户端数不支持修改' };
	}
	if (exists(form, 'ApBroadcastDisabled') &&
	    form.ApBroadcastDisabled != null && form.ApBroadcastDisabled != '') {
		let broadcast_disabled = integer(form.ApBroadcastDisabled);
		if (broadcast_disabled != 0 && broadcast_disabled != 1)
			return { ok:false, error:'广播状态无效' };
		if ((broadcast_disabled == 1) != (live.hidden === true))
			return { ok:false, error:'隐藏 SSID 不支持修改' };
	}
	if (exists(form, 'ApIsolate') && form.ApIsolate != null && form.ApIsolate != '') {
		if (integer(form.ApIsolate) != 0)
			return { ok:false, error:'客户端隔离不支持修改' };
	}
	if (exists(form, 'ChipIndex') && form.ChipIndex != null && form.ChipIndex != '') {
		let chip = integer(form.ChipIndex);
		if (chip == null || '' + chip != chip_index(live))
			return { ok:false, error:'无线频段切换不受支持' };
	}
	if (exists(form, 'AccessPointIndex') &&
	    form.AccessPointIndex != null && form.AccessPointIndex != '') {
		if (integer(form.AccessPointIndex) != 0)
			return { ok:false, error:'热点索引无效' };
	}

	let applied = [];
	let renamed = false;
	if (ssid != live.ssid) {
		let result = apply_setting('ssid', ssid);
		if (!result.ok)
			return {
				ok:false,
				error:safe_error(result.reply?.error, form, '热点名称更新失败')
			};
		renamed = true;
		push(applied, 'ssid');
	}
	if (secured && key_changed) {
		let result = apply_setting('key', password);
		if (!result.ok) {
			if (renamed) {
				let rollback = apply_setting('ssid', live.ssid);
				if (!rollback.ok)
					return { ok:false, error:'热点密码更新失败，名称回退未确认' };
			}
			return {
				ok:false,
				error:safe_error(result.reply?.error, form, '热点密码更新失败')
			};
		}
		push(applied, 'key');
	}
	return { ok:true, result:'success', applied:applied };
}

function action(form) {
	if (type(form) != 'object' || form == null || type(form) == 'array')
		return { ok:false, error:'热点操作参数无效' };
	if (form.action == 'switchWiFiModule') {
		let value = integer(form.SwitchOption);
		if (value != 0 && value != 1)
			return { ok:false, error:'热点开关参数无效' };
		return switch_owner(value == 1, form);
	}
	if (form.action == 'switchWiFiChip') {
		let chip = form.ChipEnum;
		if (type(chip) != 'string' || (chip != 'chip1' && chip != 'chip2'))
			return { ok:false, error:'无线频段参数无效' };
		let live = current();
		if (live == null)
			return { ok:false, error:'No hotspot configured' };
		let requested = chip == 'chip1' ? '0' : '1';
		if (requested != chip_index(live))
			return { ok:false, error:'无线频段切换不受支持' };
		return switch_owner(true, form);
	}
	if (form.action == 'setAccessPointInfo')
		return configure(form);
	return { ok:false, error:'不支持的热点操作' };
}

function bridge_reply(result, form) {
	if (result.ok === true) {
		let data = { result:'success' };
		if (type(result.applied) == 'array')
			data.applied = result.applied;
		ok(data);
		return;
	}
	fail(safe_error(result.error, form, FALLBACK_WRITE_ERROR));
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
		ok(fields());
		return;
	}
	if (request.op == 'action') {
		if (type(request.form) != 'object' || request.form == null ||
		    type(request.form) == 'array') {
			fail('NX302J 热点操作参数无效');
			return;
		}
		bridge_reply(action(request.form), request.form);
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
