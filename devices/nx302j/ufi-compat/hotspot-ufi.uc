'use strict';
// NX302J_UFI_HOTSPOT_PROJECTION_V1
import { cursor } from 'uci';
import { connect } from 'ubus';
import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function whole(value, expression) {
	let matched = match('' + value, expression);
	return matched && matched[0] === '' + value ? matched : null;
}

function bus_call(object, method, args) {
	let bus = null;
	let result = null;
	try {
		bus = connect();
		let reply = bus.call(object, method, args ?? {});
		if (type(reply) == 'object')
			result = reply;
	}
	catch (error) {
		result = null;
	}
	if (bus && type(bus.disconnect) == 'function') {
		try { bus.disconnect(); } catch (error) {}
	}
	return result;
}

function valid_ssid(value) {
	if (type(value) != 'string' || !length(value) || length(value) > 32)
		return false;
	if (trim(value) != value)
		return false;
	for (let offset = 0; offset < length(value); offset++) {
		let code = ord(value, offset);
		if (code < 32 || code == 127)
			return false;
	}
	return true;
}

function valid_key(value) {
	if (type(value) != 'string' || length(value) < 8 || length(value) > 63)
		return false;
	if (trim(value) != value)
		return false;
	return whole(value, /^[ -~]+$/) != null;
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

function band_name(value, channel) {
	if (type(value) == 'string' && length(value)) {
		let lowered = lc(value);
		if (index(['2g', '2.4g', 'bg', 'g', 'b'], lowered) >= 0)
			return '2G';
		if (index(['5g', '5ghz', 'a', 'ac', 'ax'], lowered) >= 0)
			return '5G';
	}
	if (channel != null && match('' + channel, /^[0-9]+$/))
		return int(channel, 10) <= 14 ? '2G' : '5G';
	return '';
}

function frequency(channel, band) {
	if (channel == null || !match('' + channel, /^[0-9]+$/))
		return null;
	let number = int(channel, 10);
	if (band == '5G' || number > 14)
		return 5000 + number * 5;
	return 2407 + number * 5;
}

function read_key(cursor_value, config_value) {
	let key = cursor_value.get('wireless', config_value.iface, 'key');
	return type(key) == 'string' ? key : '';
}

function snapshot(cursor_value) {
	let config_value = hotspot.config(cursor_value);
	if (!config_value.available)
		return { known:false, error:'' };

	let ifname = cursor_value.get('wireless', config_value.iface, 'ifname');
	if (type(ifname) != 'string' || !length(ifname))
		ifname = 'wlan0';
	let owner = 'hostapd.' + ifname;
	let runtime = bus_call('network.wireless', 'status', {});
	let radio = runtime ? runtime[config_value.radio] : null;
	let hostapd = bus_call(owner, 'get_status', {});
	let enabled = config_value.enabled === true;
	let running = radio && radio.up === true;
	let hostapd_up = hostapd == null || hostapd.status == 'ENABLED' ||
		hostapd.state == 'ENABLED';
	let up = enabled && running !== false && hostapd_up;

	let clients = [];
	if (up) {
		let reply = bus_call(owner, 'get_clients', {});
		if (reply && type(reply.clients) == 'object') {
			for (let mac in reply.clients) {
				let item = reply.clients[mac];
				if (type(item) == 'object' &&
				    (item.assoc === true || item.authorized === true))
					push(clients, { mac:lc(mac), via:'wifi' });
			}
		}
	}

	let channel = config_value.channel ?? null;
	let band = band_name(config_value.band, channel);
	let freq = hostapd ? hostapd.freq : null;
	if (type(freq) != 'int' && type(freq) != 'double')
		freq = frequency(channel, band);
	let revision = config_value.qr_revision;
	let qr_revision = type(revision) == 'string' ? revision : '' + (revision ?? 0);

	return {
		known:true,
		wifi:{
			ssid:config_value.ssid,
			up:up,
			enabled:up,
			state:up ? 'on' : 'off',
			secured:config_value.secured === true,
			hidden:config_value.hidden === true,
			encryption:config_value.encryption,
			channel:channel,
			band:band,
			freq:freq,
			qr_revision:qr_revision,
			error:''
		},
		clients:clients
	};
}

function set_state(cursor_value, on) {
	if (type(on) != 'bool')
		return { status:400, ok:false, error:'热点开关参数无效' };
	let result = hotspot.set(cursor_value, on);
	if (result && result.ok === true)
		return { ok:true, item:{ id:'enabled', value:on } };
	return { status:503, ok:false, error:on ? '热点开启未确认' : '热点关闭未确认' };
}

function apply_setting(cursor_value, id, value) {
	let config_value = hotspot.config(cursor_value);
	if (!config_value.available)
		return { status:404, ok:false, error:'No hotspot configured' };
	let field = id;
	if (id == 'password' || id == 'passphrase' || id == 'wpa_passphrase')
		field = 'key';
	if (field != 'ssid' && field != 'key')
		return { status:400, ok:false, error:'热点设置参数无效' };
	if (field == 'ssid') {
		if (!valid_ssid(value))
			return { status:400, ok:false, error:'热点名称无效' };
	}
	else if (!valid_key(value)) {
		return { status:400, ok:false, error:'热点密码格式无效' };
	}
	try {
		cursor_value.set('wireless', config_value.iface, field, value);
		if (!cursor_value.commit('wireless'))
			return { status:500, ok:false, error:'热点配置保存失败' };
		system('(wifi reload) >/dev/null 2>&1 &');
		return { ok:true, item:{ id:field, value:field == 'key' ? '' : value, reload:true } };
	}
	catch (error) {
		return { status:500, ok:false, error:'热点设置更新失败' };
	}
}

return function(method, path, body) {
	let cursor_value = cursor();
	if (type(method) != 'string' || type(path) != 'string')
		return null;
	if (method == 'GET' && path == '/snapshot')
		return snapshot(cursor_value);
	if (method == 'GET' && path == '/wifi-key') {
		let config_value = hotspot.config(cursor_value);
		if (!config_value.available)
			return { available:false, key:null, error:'热点配置不可读' };
		return { available:true, key:read_key(cursor_value, config_value) };
	}
	if (method == 'POST' && path == '/wifi') {
		if (type(body) != 'object' || body == null || type(body) == 'array')
			return { status:400, ok:false, error:'热点开关参数无效' };
		return set_state(cursor_value, body.on);
	}
	if (method == 'POST' && path == '/settings/hotspot') {
		if (type(body) != 'object' || body == null || type(body) == 'array' ||
		    !exists(body, 'id') || !exists(body, 'value'))
			return { status:400, ok:false, error:'热点设置参数无效' };
		if (body.id == 'enabled')
			return set_state(cursor_value, body.value);
		return apply_setting(cursor_value, body.id, body.value);
	}
	if (method == 'GET' && path == '/settings/hotspot') {
		let state = snapshot(cursor_value);
		if (!state.known)
			return { ok:false, error:'No hotspot configured' };
		let connected = 0;
		for (let offset = 0; offset < length(state.clients); offset++)
			connected++;
		let default_route = false;
		try {
			let route = bus_call('network.interface.wan', 'status', {});
			default_route = route != null && route.up === true;
		}
		catch (error) {
			default_route = false;
		}
		let config_value = hotspot.config(cursor_value);
		return {
			id:'hotspot',
			label:'热点状态',
			items:[
				{ id:'enabled', label:'无线热点', type:'toggle',
				  value:state.wifi.up, note:'仅控制本次开机，开启需要数秒' },
				{ id:'ssid', label:'热点名称', type:'info',
				  value:state.wifi.ssid, editable:true },
				{ id:'key', label:'修改密码', type:'password', value:null,
				  configured:state.wifi.secured, editable:true, reload:true },
				{ id:'channel', label:'信道', type:'info',
				  value:state.wifi.channel ?? '' },
				{ id:'count', label:'已连接设备', type:'info',
				  value:'' + connected },
				{ id:'wan', label:'互联网出口', type:'info',
				  value:default_route ? '有默认路由' : '未连接' }
			]
		};
	}
	return null;
};
