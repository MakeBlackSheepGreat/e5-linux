#!/usr/bin/ucode
// NX302J_UFI_DEVICE_V1
// Read-only aggregation candidate for UFI Panel device management.

'use strict';

import * as fs from 'fs';
import { cursor } from 'uci';
import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc';

const SCHEMA = 'nx302j-ufi-device-v1';
const MAX_SOURCE_BYTES = 262144;
const MAX_FILE_BYTES = 262144;
const UBUS_TIMEOUT = 4;
const RAW_ROOT = getenv('UFI_DEVICE_ROOT') || '/';
const ROOT = RAW_ROOT == '/' ? '/' : replace(RAW_ROOT, /\/+$/, '');
const STORAGE_PATH = getenv('UFI_DEVICE_STORAGE_PATH') || '/';
const HOTSPOT_SOURCE = 'hotspot.uc';
const HOTSPOT_IFACE = 'default_radio0';
const HOTSPOT_RADIO = 'radio0';
const HOTSPOT_OWNER = 'hostapd.wlan0';
const HOTSPOT_MANAGER = 'netifd';
const DEVICE_USB = '/usr/libexec/unisoc-modem/device-usb';

const ALLOWED_UBUS = {
	'e5-charge': { get: true },
	'nxboot': { status: true }
};

const ROLE_POLICIES = ['auto', 'device', 'host'];
const CURRENT_ROLES = ['host', 'device', 'none'];
const ROLE_TARGETS = ['auto', 'device', 'host'];
const CONTROL_LINUX = '5f61000042434142010200002f009e00000000000000000000000000fea6e768';
const CONTROL_LINUX_CONSUMED = '5f61000042434142010200001f009e000000000000000000000000001de3ff99';
const CONTROL_LINUX_LEGACY = '5f61000042434142010200002f001e000000000000000000000000001c4994eb';
const CONTROL_LINUX_LEGACY_CONSUMED = '5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a';
const CONTROL_ANDROID = '5f62000042434142010200001e009f0000000000000000000000000039be0c19';
const CONTROL_ANDROID_CONSUMED = '5f62000042434142010200001e008f000000000000000000000000005582be7f';
const CONTROL_ANDROID_LEGACY = '5f62000042434142010200009e009f00000000000000000000000000cd53f145';

function rootPath(absolute) {
	if (ROOT == '/')
		return absolute;
	return ROOT + absolute;
}

function virtualPath(path) {
	if (ROOT != '/' && index(path, ROOT + '/') == 0)
		return substr(path, length(ROOT));
	return path;
}

function parentPath(path) {
	return replace(path, /\/[^/]+$/, '');
}

function baseName(path) {
	return replace(path, /^.*\//, '');
}

function hasControl(value) {
	for (let offset = 0; offset < length(value); offset++) {
		let code = ord(value, offset);
		if (code < 32 || code == 127)
			return true;
	}
	return false;
}

function validHotspotOwner(value) {
	return type(value) == 'string' &&
		match(value, /^hostapd\.[A-Za-z0-9_.:-]+$/);
}

function cleanText(value, limit) {
	if (type(value) != 'string')
		return '';
	if (length(value) > limit || hasControl(value))
		return '';
	return value;
}

function safeCode(value) {
	if (type(value) != 'string')
		return '';
	let text = trim(value);
	if (!length(text) || length(text) > 80 ||
	    !match(text, /^[A-Za-z0-9_.:-]+$/))
		return '';
	return text;
}

function flag(value) {
	if (value === true || value === 1 || value === '1')
		return true;
	if (value === false || value === 0 || value === '0')
		return false;
	return null;
}

function optionalFlag(value, fallback) {
	let parsed = flag(value);
	return parsed == null ? fallback : parsed;
}

function inList(values, value) {
	return type(values) == 'array' && index(values, value) >= 0;
}

function oneDecimal(value) {
	if (value < 0)
		value = 0;
	if (value > 100)
		value = 100;
	let tenths = int(value * 10 + 0.5);
	let whole = int(tenths / 10);
	let fraction = tenths - whole * 10;
	return '' + whole + '.' + fraction;
}

function sourceOk() {
	return { ok:true, state:'ok', error:'', detail:'' };
}

function sourceFail(code, detail) {
	return { ok:false, state:'error', error:code, detail:detail || code };
}

function addProblem(errors, source, code, message) {
	push(errors, { source:source, code:code, message:message });
}

function readTextFile(absolute) {
	try {
		let value = fs.readfile(rootPath(absolute));
		if (type(value) != 'string' || length(value) > MAX_FILE_BYTES)
			return null;
		return value;
	}
	catch (error) {
		return null;
	}
}

function readTrimmed(absolute) {
	let value = readTextFile(absolute);
	return value == null ? null : trim(value);
}

function readInteger(absolute) {
	let value = readTrimmed(absolute);
	if (value == null || !length(value) || !match(value, /^-?[0-9]+$/))
		return null;
	return int(value, 10);
}

function listGlob(absolutePattern) {
	let virtual = [];
	try {
		let values = fs.glob(rootPath(absolutePattern));
		if (type(values) != 'array')
			return virtual;
		for (let offset = 0; offset < length(values); offset++)
			push(virtual, virtualPath(values[offset]));
		return virtual;
	}
	catch (error) {
		return [];
	}
}

function runUbus(object, method) {
	let allowed = ALLOWED_UBUS[object];
	if (!allowed || allowed[method] !== true)
		return { ok:false, code:'internal_method_rejected', message:'内部状态来源不在只读白名单' };

	let command = 'ubus -t ' + UBUS_TIMEOUT + ' call ' + object + ' ' + method + " '{}'";
	let pipe = null;
	try {
		pipe = fs.popen(command, 'r');
	}
	catch (error) {
		pipe = null;
	}
	if (!pipe)
		return { ok:false, code:'ubus_unavailable', message:'无法启动 ubus 只读调用' };

	let output = '';
	try {
		output = pipe.read('all') ?? '';
	}
	catch (error) {
		try { pipe.close(); } catch (closeError) {}
		return { ok:false, code:'ubus_read_failed', message:'ubus 只读输出读取失败' };
	}

	let code = null;
	try {
		code = pipe.close();
	}
	catch (error) {
		return { ok:false, code:'ubus_close_failed', message:'ubus 只读进程状态读取失败' };
	}

	if (type(output) != 'string')
		output = '';
	if (length(output) > MAX_SOURCE_BYTES)
		return { ok:false, code:'source_too_large', message:'状态来源输出超过大小限制' };
	if (code != 0) {
		// libubus UBUS_STATUS_TIMEOUT is 7. Some CLI builds propagate it
		// directly, while negative-return builds surface it as 249.
		if (code == 7 || code == -7 || code == 249)
			return { ok:false, code:'ubus_timeout', message:'状态来源响应超时' };
		return { ok:false, code:'ubus_call_failed', message:'状态来源调用失败' };
	}
	if (!length(trim(output)))
		return { ok:false, code:'ubus_empty', message:'状态来源返回空输出' };

	let parsed = null;
	try {
		parsed = json(output);
	}
	catch (error) {
		return { ok:false, code:'invalid_json', message:'状态来源返回的 JSON 无法解析' };
	}
	if (type(parsed) != 'object' || parsed == null || type(parsed) == 'array')
		return { ok:false, code:'invalid_object', message:'状态来源返回的 JSON 不是对象' };
	return { ok:true, raw:parsed };
}

function runUsbState() {
	let command = rootPath(DEVICE_USB) + ' get';
	let pipe = null;
	try {
		pipe = fs.popen(command, 'r');
	}
	catch (error) {
		pipe = null;
	}
	if (!pipe)
		return { ok:false, code:'usb_unavailable', message:'无法启动 USB 状态读取' };
	let output = '';
	try {
		output = pipe.read('all') ?? '';
	}
	catch (error) {
		try { pipe.close(); } catch (closeError) {}
		return { ok:false, code:'usb_read_failed', message:'USB 状态读取失败' };
	}
	let code = null;
	try {
		code = pipe.close();
	}
	catch (error) {
		return { ok:false, code:'usb_close_failed', message:'USB 状态进程失败' };
	}
	if (type(output) != 'string')
		output = '';
	if (length(output) > MAX_SOURCE_BYTES)
		return { ok:false, code:'source_too_large', message:'USB 状态输出超过大小限制' };
	if (code != 0)
		return { ok:false, code:'usb_command_failed', message:'USB 状态命令失败' };
	if (!length(trim(output)))
		return { ok:false, code:'usb_empty', message:'USB 状态返回空输出' };
	let parsed = null;
	try {
		parsed = json(output);
	}
	catch (error) {
		return { ok:false, code:'invalid_json', message:'USB 状态 JSON 无法解析' };
	}
	if (type(parsed) != 'object' || parsed == null || type(parsed) == 'array')
		return { ok:false, code:'invalid_object', message:'USB 状态 JSON 不是对象' };
	return { ok:true, raw:parsed };
}

function unavailableCharge(code, detail) {
	return {
		ok:false,
		source:'unavailable',
		source_ok:false,
		source_conflict:false,
		supported:false,
		available:false,
		capacity:null,
		current_ma:null,
		status:'',
		online:false,
		enabled:false,
		start:null,
		stop:null,
		power_on:false,
		full_once:false,
		paused:false,
		stopped:false,
		reason:'',
		pending:false,
		nx_gate:false,
		charge_type:'',
		error:code || 'charge_unavailable',
		detail:detail || ''
	};
}

function normalizeCharge(raw, sourceName) {
	let okFlag = flag(raw.ok);
	if (okFlag !== true) {
		let code = safeCode(raw.error);
		if (!match(code, /^charge_[a-z_]+$/))
			code = 'source_rejected';
		return {
			valid:false,
			record:sourceFail(code, sourceName + ' 返回不可用'),
			value:null
		};
	}

	let requiredBooleans = ['available', 'online', 'enabled', 'power_on', 'full_once', 'stopped'];
	let booleans = {};
	for (let offset = 0; offset < length(requiredBooleans); offset++) {
		let key = requiredBooleans[offset];
		let parsed = flag(raw[key]);
		if (parsed == null)
			return {
				valid:false,
				record:sourceFail('source_contract_invalid', sourceName + ' 缺少合法布尔字段'),
				value:null
			};
		booleans[key] = parsed;
	}

	let capacity = raw.capacity;
	if (capacity != null) {
		if (type(capacity) != 'int' || capacity < 0 || capacity > 100)
			return {
				valid:false,
				record:sourceFail('source_contract_invalid', sourceName + ' 电量字段无效'),
				value:null
			};
	}

	let currentMa = raw.current_ma;
	if (currentMa != null && type(currentMa) != 'int' && type(currentMa) != 'double')
		return {
			valid:false,
			record:sourceFail('source_contract_invalid', sourceName + ' 电流字段无效'),
			value:null
		};

	let start = raw.start;
	let stop = raw.stop;
	if (type(start) != 'int' || type(stop) != 'int' || start < 0 || start > 100 || stop < 0 || stop > 100)
		return {
			valid:false,
			record:sourceFail('source_contract_invalid', sourceName + ' 阈值字段无效'),
			value:null
		};

	let status = raw.status == null ? '' : cleanText(raw.status, 64);
	let reason = raw.reason == null ? '' : cleanText(raw.reason, 64);
	let chargeType = raw.charge_type == null ? '' : cleanText(raw.charge_type, 64);
	if ((raw.status != null && type(raw.status) != 'string') ||
	    (raw.reason != null && type(raw.reason) != 'string') ||
	    (raw.charge_type != null && type(raw.charge_type) != 'string') ||
	    (type(raw.status) == 'string' && length(raw.status) && !length(status)) ||
	    (type(raw.reason) == 'string' && length(raw.reason) && !length(reason)) ||
	    (type(raw.charge_type) == 'string' && length(raw.charge_type) && !length(chargeType)))
		return {
			valid:false,
			record:sourceFail('source_contract_invalid', sourceName + ' 文本字段无效'),
			value:null
		};

	let value = {
		ok:true,
		source:sourceName,
		source_ok:true,
		source_conflict:false,
		supported:optionalFlag(raw.supported, false),
		available:booleans.available,
		capacity:capacity == null ? null : capacity,
		current_ma:currentMa == null ? null : currentMa,
		status:status,
		online:booleans.online,
		enabled:booleans.enabled,
		start:start,
		stop:stop,
		power_on:booleans.power_on,
		full_once:booleans.full_once,
		paused:optionalFlag(raw.paused, false),
		stopped:booleans.stopped,
		reason:reason,
		pending:optionalFlag(raw.pending, false),
		nx_gate:optionalFlag(raw.nx_gate, false),
		charge_type:chargeType,
		error:'',
		detail:''
	};
	return { valid:true, record:sourceOk(), value:value };
}

function readChargeSource(object, errors) {
	let reply = runUbus(object, 'get');
	if (!reply.ok) {
		let record = sourceFail(reply.code, reply.message);
		addProblem(errors, object, reply.code, reply.message);
		return { valid:false, record:record, value:null };
	}
	let normalized = normalizeCharge(reply.raw, object);
	if (!normalized.valid)
		addProblem(errors, object, normalized.record.error, normalized.record.detail);
	return normalized;
}

function normalizeUsbLink(raw) {
	if (type(raw) != 'object' || raw == null || type(raw) == 'array')
		return { state:'unavailable', links:[] };
	let state = raw.state;
	if (!inList(['connected', 'disconnected', 'unavailable'], state))
		state = 'unavailable';
	let links = [];
	if (type(raw.links) == 'array') {
		for (let offset = 0; offset < length(raw.links); offset++) {
			let item = raw.links[offset];
			if (type(item) != 'object' || item == null)
				continue;
			let link = {};
			if (type(item.mbps) == 'int' || type(item.mbps) == 'double')
				link.mbps = item.mbps;
			let speed = cleanText(item.speed, 32);
			if (length(speed))
				link.speed = speed;
			if (exists(link, 'mbps') || exists(link, 'speed'))
				push(links, link);
		}
	}
	return { state:state, links:links };
}

function unavailableUsb(code, detail) {
	return {
		ok:false,
		source:'device-usb.get',
		source_ok:false,
		role:'none',
		policy:'',
		usb_link:{ state:'unavailable', links:[] },
		role_auto:false,
		host_supported:false,
		force_role_supported:false,
		role_override:'',
		role_backend:'unavailable',
		role_control:'',
		role_probe_error:cleanText(detail, 160),
		role_contract:{
			version:1,
			backend:'unavailable',
			control:'',
			control_real:'',
			status:'',
			supported:[],
			roles:{ auto:false, device:false, host:false },
			boot_auto:false,
			ncm_priority:true,
			readback:true,
			rollback:true,
			error:cleanText(detail, 160)
		},
		role_supported:[],
		role_target:'',
		role_pending:false,
		role_error:false,
		net_mode:'',
		net_scope:'',
		net_auto:false,
		net_available:false,
		net_current:'',
		net_next:'',
		net_policy_error:false,
		net_supported:[],
		net_boot:{ mode:'', error:'' },
		lan_auto:false,
		pending:false,
		requested_role:'',
		last_error:code || '',
		error:code || 'usb_unavailable'
	};
}

function readUsbState(errors) {
	let reply = runUsbState();
	if (!reply.ok) {
		addProblem(errors, 'device-usb', reply.code, reply.message);
		return unavailableUsb(reply.code, reply.message);
	}
	let raw = reply.raw;
	let okFlag = flag(raw.ok);
	if (okFlag !== true) {
		let code = safeCode(raw.error);
		if (!length(code))
			code = 'source_rejected';
		addProblem(errors, 'device-usb', code, 'USB 状态来源返回不可用');
		return unavailableUsb(code, 'USB 状态来源返回不可用');
	}

	if (!inList(ROLE_TARGETS, raw.role) && !inList(CURRENT_ROLES, raw.role)) {
		addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB 当前角色字段无效');
		return unavailableUsb('usb_contract_invalid', 'USB 当前角色字段无效');
	}
	if (!inList(ROLE_POLICIES, raw.policy)) {
		addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB 策略字段无效');
		return unavailableUsb('usb_contract_invalid', 'USB 策略字段无效');
	}
	if (type(raw.role_supported) != 'array') {
		addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB 能力列表无效');
		return unavailableUsb('usb_contract_invalid', 'USB 能力列表无效');
	}

	let supported = [];
	for (let offset = 0; offset < length(raw.role_supported); offset++) {
		let role = raw.role_supported[offset];
		if (!inList(ROLE_TARGETS, role) || inList(supported, role)) {
			addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB 能力列表包含无效或重复角色');
			return unavailableUsb('usb_contract_invalid', 'USB 能力列表包含无效或重复角色');
		}
		push(supported, role);
	}

	let hostDeclared = flag(raw.host_supported);
	if (hostDeclared == null) {
		addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB Host 能力字段无效');
		return unavailableUsb('usb_contract_invalid', 'USB Host 能力字段无效');
	}
	let forceRole = raw.force_role_supported == null ? false : flag(raw.force_role_supported);
	if (forceRole == null) {
		addProblem(errors, 'device-usb', 'usb_contract_invalid', 'USB 强制角色能力字段无效');
		return unavailableUsb('usb_contract_invalid', 'USB 强制角色能力字段无效');
	}

	let contractProblems = [];
	if (forceRole === true) {
		push(contractProblems, 'USB 强制角色能力必须保持关闭');
		forceRole = false;
	}
	let roleOverride = raw.role_override == null ? '' : cleanText(raw.role_override, 32);
	if (raw.role_override != null && type(raw.role_override) != 'string') {
		push(contractProblems, 'USB 角色覆盖字段无效');
		roleOverride = '';
	}
	if (length(roleOverride)) {
		push(contractProblems, 'USB 角色覆盖必须为空');
		roleOverride = '';
	}
	let hostEffective = hostDeclared && inList(supported, 'host');
	if (hostDeclared && !inList(supported, 'host'))
		push(contractProblems, 'USB Host 能力声明与能力列表不一致');

	for (let offset = 0; offset < length(contractProblems); offset++)
		addProblem(errors, 'device-usb', 'usb_contract_invalid', contractProblems[offset]);

	let roleBackend = cleanText(raw.role_backend, 64);
	let roleControl = cleanText(raw.role_control, 256);
	let roleProbeError = cleanText(raw.role_probe_error, 160);
	let roleTarget = cleanText(raw.role_target, 16);
	if (!inList(ROLE_TARGETS, roleTarget) && length(roleTarget))
		roleTarget = '';
	let requestedRole = cleanText(raw.requested_role, 16);
	if (!inList(ROLE_TARGETS, requestedRole) && length(requestedRole))
		requestedRole = roleTarget;

	let netSupported = [];
	if (type(raw.net_supported) == 'array') {
		for (let offset = 0; offset < length(raw.net_supported); offset++) {
			let mode = cleanText(raw.net_supported[offset], 16);
			if (length(mode) && !inList(netSupported, mode))
				push(netSupported, mode);
		}
	}
	let netMode = cleanText(raw.net_mode, 16);
	let netScope = cleanText(raw.net_scope, 16);
	let netCurrent = cleanText(raw.net_current, 32);
	let netNext = cleanText(raw.net_next, 16);
	let netBootMode = '';
	let netBootError = '';
	if (type(raw.net_boot) == 'object' && raw.net_boot != null && type(raw.net_boot) != 'array') {
		netBootMode = cleanText(raw.net_boot.mode, 16);
		netBootError = cleanText(raw.net_boot.error, 160);
	}

	let roleContract = {
		version:1,
		backend:roleBackend,
		control:roleControl,
		control_real:'',
		status:'',
		supported:supported,
		roles:{
			auto:inList(supported, 'auto'),
			device:inList(supported, 'device'),
			host:hostEffective
		},
		boot_auto:false,
		ncm_priority:true,
		readback:true,
		rollback:true,
		error:roleProbeError
	};
	if (type(raw.role_contract) == 'object' && raw.role_contract != null &&
	    type(raw.role_contract) != 'array') {
		let rc = raw.role_contract;
		roleContract.control_real = cleanText(rc.control_real, 256);
		roleContract.status = cleanText(rc.status, 256);
		let contractBackend = cleanText(rc.backend, 64);
		if (length(contractBackend))
			roleContract.backend = contractBackend;
		if (type(rc.version) == 'int' && rc.version > 0)
			roleContract.version = rc.version;
		if (flag(rc.boot_auto) === true) {
			addProblem(errors, 'device-usb', 'usb_contract_invalid',
			           'USB 开机自动角色必须保持关闭');
			roleContract.boot_auto = false;
		}
		roleContract.ncm_priority = optionalFlag(rc.ncm_priority, true);
		roleContract.readback = optionalFlag(rc.readback, true);
		roleContract.rollback = optionalFlag(rc.rollback, true);
		if (type(rc.error) == 'string')
			roleContract.error = cleanText(rc.error, 160);
	}
	if (!length(roleBackend))
		roleBackend = roleContract.backend || 'unavailable';
	if (!length(roleControl) && type(raw.role_contract) == 'object' && raw.role_contract != null)
		roleControl = cleanText(raw.role_contract.control, 256);

	let lastError = cleanText(raw.last_error, 200);
	if (!length(lastError) && optionalFlag(raw.role_error, false))
		lastError = 'USB role switch failed';

	return {
		ok:true,
		source:'device-usb.get',
		source_ok:true,
		role:raw.role,
		policy:raw.policy,
		usb_link:normalizeUsbLink(raw.usb_link),
		role_auto:optionalFlag(raw.role_auto, false),
		host_supported:hostEffective,
		force_role_supported:false,
		role_override:'',
		role_backend:roleBackend,
		role_control:roleControl,
		role_probe_error:roleProbeError,
		role_contract:roleContract,
		role_supported:supported,
		role_target:roleTarget,
		role_pending:optionalFlag(raw.role_pending, false),
		role_error:optionalFlag(raw.role_error, false),
		net_mode:netMode,
		net_scope:netScope,
		net_auto:optionalFlag(raw.net_auto, false),
		net_available:optionalFlag(raw.net_available, false),
		net_current:netCurrent,
		net_next:netNext,
		net_policy_error:optionalFlag(raw.net_policy_error, false),
		net_supported:netSupported,
		net_boot:{ mode:netBootMode, error:netBootError },
		lan_auto:optionalFlag(raw.lan_auto, false),
		pending:optionalFlag(raw.pending, optionalFlag(raw.role_pending, false)),
		requested_role:requestedRole,
		last_error:lastError,
		error:length(lastError) ? lastError : ''
	};
}

function unavailableBoot(code, detail) {
	return {
		ok:false,
		source:'nxboot.status',
		source_ok:false,
		helper_schema:'',
		profile:'nx302j',
		capabilities:{
			default_openwrt:false,
			android_switch:false,
			android_once_handoff:false,
			android_once_automatic_return:false,
			rearm:false,
			auto_default:false,
			reboot_scheduling:false,
			linux_success_marking:false
		},
		default:'unknown',
		default_intent:'',
		next_boot:'unknown',
		control_hex:'',
		warning:'',
		linux_slot:'a',
		android_slot:'b',
		linux_successful:false,
		android_b_preserved:false,
		bounded_trial_required:true,
		pending_android_once:false,
		automatic_return:false,
		return_contract:'not_applicable',
		android_once_upstream_equivalent:'android_switch',
		reboot_required:false,
		reboot_scheduled:false,
		error:code || 'boot_unavailable',
		detail:detail || ''
	};
}

function bootContractProblem(raw) {
	if (raw.profile != 'nx302j' || raw.helper_schema != 'nx302j-boot-helper-v1')
		return 'boot helper identity mismatch';
	if (raw.linux_slot != 'a' || raw.android_slot != 'b')
		return 'boot helper slot contract mismatch';
	if (raw.linux_successful !== false)
		return 'boot helper linux success claim rejected';
	if (raw.android_b_preserved !== true)
		return 'boot helper Android fallback claim rejected';
	if (raw.bounded_trial_required !== true)
		return 'boot helper bounded trial claim rejected';
	if (raw.automatic_return !== false)
		return 'boot helper automatic return claim rejected';
	if (raw.reboot_scheduled !== false)
		return 'boot helper reboot scheduling rejected';
	if (raw.android_once_upstream_equivalent != 'android_switch')
		return 'boot helper Android once contract mismatch';
	if (raw.default != 'openwrt' && raw.default != 'android')
		return 'boot helper default target invalid';
	if ((raw.default == 'openwrt' && raw.default_intent != 'linux') ||
	    (raw.default == 'android' && raw.default_intent != 'android'))
		return 'boot helper default intent mismatch';
	if (raw.next_boot != 'openwrt' && raw.next_boot != 'android')
		return 'boot helper next target invalid';
	if (type(raw.control_hex) != 'string' ||
	    !match(raw.control_hex, /^[0-9a-f]{64}$/))
		return 'boot helper control record invalid';

	let warning = '';
	if (raw.control_hex == CONTROL_LINUX ||
	    raw.control_hex == CONTROL_LINUX_LEGACY) {
		if (raw.next_boot != 'openwrt' || raw.warning != 'none')
			return 'boot helper control contract mismatch';
	}
	else if (raw.control_hex == CONTROL_LINUX_CONSUMED ||
	         raw.control_hex == CONTROL_LINUX_LEGACY_CONSUMED) {
		if (raw.next_boot != 'android' || raw.warning != 'linux_trial_consumed')
			return 'boot helper control contract mismatch';
		warning = 'linux_trial_consumed';
	}
	else if (raw.control_hex == CONTROL_ANDROID ||
	         raw.control_hex == CONTROL_ANDROID_CONSUMED) {
		if (raw.next_boot != 'android' || raw.warning != 'none')
			return 'boot helper control contract mismatch';
	}
	else if (raw.control_hex == CONTROL_ANDROID_LEGACY) {
		if (raw.next_boot != 'android' || raw.warning != 'legacy_android_a_success_bit')
			return 'boot helper control contract mismatch';
		warning = 'legacy_android_a_success_bit';
	}
	else
		return 'boot helper control contract mismatch';
	if (raw.warning != 'none' && raw.warning != warning)
		return 'boot helper warning contract mismatch';

	if (type(raw.pending_android_once) != 'bool')
		return 'boot helper Android once pending invalid';
	if (raw.pending_android_once === true) {
		if (raw.default != 'openwrt' || raw.default_intent != 'linux' ||
		    raw.next_boot != 'android' ||
		    raw.return_contract != 'android_handoff_required')
			return 'boot helper Android once contract mismatch';
	}
	else if (raw.return_contract != 'not_applicable')
		return 'boot helper Android once contract mismatch';

	if (type(raw.capabilities) != 'object' || raw.capabilities == null ||
	    type(raw.capabilities) == 'array')
		return 'boot helper capability contract rejected';
	let caps = raw.capabilities;
	if (caps.default_openwrt !== true || caps.android_switch !== true ||
	    caps.android_once_handoff !== true || caps.rearm !== true ||
	    caps.auto_default !== true ||
	    caps.android_once_automatic_return !== false ||
	    caps.reboot_scheduling !== false || caps.linux_success_marking !== false)
		return 'boot helper capability contract rejected';

	let expectedReboot = raw.pending_android_once === true ||
		(raw.next_boot == 'openwrt' && raw.default == 'android') ||
		(raw.next_boot == 'android' && raw.default == 'openwrt');
	if (type(raw.reboot_required) != 'bool' || raw.reboot_required !== expectedReboot)
		return 'boot helper reboot requirement contract mismatch';
	return '';
}

function readBootState(errors) {
	let reply = runUbus('nxboot', 'status');
	if (!reply.ok) {
		addProblem(errors, 'nx-boot', reply.code, reply.message);
		return unavailableBoot(reply.code, reply.message);
	}

	let raw = reply.raw;
	let okFlag = flag(raw.ok);
	if (okFlag !== true) {
		let code = safeCode(raw.error);
		let warning = safeCode(raw.warning);
		if (code == 'unexpected_control' || warning == 'unexpected_control') {
			addProblem(errors, 'nx-boot', 'boot_unexpected_control',
			           '启动控制记录不属于 NX302J 安全模板');
			return unavailableBoot('boot_unexpected_control',
			                       '启动控制记录不属于 NX302J 安全模板');
		}
		if (!length(code))
			code = 'source_rejected';
		addProblem(errors, 'nx-boot', code, '启动兼容状态来源返回不可用');
		return unavailableBoot(code, '启动兼容状态来源返回不可用');
	}

	let problem = bootContractProblem(raw);
	if (length(problem)) {
		addProblem(errors, 'nx-boot', 'boot_contract_invalid', problem);
		return unavailableBoot('boot_contract_invalid', problem);
	}

	let caps = raw.capabilities;
	return {
		ok:true,
		source:'nxboot.status',
		source_ok:true,
		helper_schema:raw.helper_schema,
		profile:raw.profile,
		capabilities:{
			default_openwrt:caps.default_openwrt,
			android_switch:caps.android_switch,
			android_once_handoff:caps.android_once_handoff,
			android_once_automatic_return:caps.android_once_automatic_return,
			rearm:caps.rearm,
			auto_default:caps.auto_default,
			reboot_scheduling:caps.reboot_scheduling,
			linux_success_marking:caps.linux_success_marking
		},
		default:raw.default,
		default_intent:raw.default_intent,
		next_boot:raw.next_boot,
		control_hex:raw.control_hex,
		warning:raw.warning,
		linux_slot:raw.linux_slot,
		android_slot:raw.android_slot,
		linux_successful:false,
		android_b_preserved:true,
		bounded_trial_required:true,
		pending_android_once:raw.pending_android_once,
		automatic_return:false,
		return_contract:raw.return_contract,
		android_once_upstream_equivalent:raw.android_once_upstream_equivalent,
		reboot_required:raw.reboot_required,
		reboot_scheduled:false,
		error:'',
		detail:''
	};
}

function readSelinuxStatus() {
	let absolute = '/sys/fs/selinux/enforce';
	let value = null;
	try {
		value = fs.readfile(rootPath(absolute));
	}
	catch (error) {
		value = null;
	}
	if (type(value) != 'string' || length(value) > MAX_FILE_BYTES) {
		return {
			status:'Disabled',
			state:'disabled',
			available:false,
			source:absolute
		};
	}
	let enforcing = trim(value) == '1';
	return {
		status:enforcing ? 'Enforcing' : 'Permissive',
		state:enforcing ? 'enforcing' : 'permissive',
		available:true,
		source:absolute
	};
}

function readModel() {
	let paths = [
		'/sys/firmware/devicetree/base/model',
		'/sys/devices/virtual/dmi/id/product_name',
		'/proc/device-tree/model'
	];
	for (let offset = 0; offset < length(paths); offset++) {
		let raw = readTrimmed(paths[offset]);
		if (raw == null || !length(raw))
			continue;
		let model = trim(replace(raw, /\x00/g, ''));
		if (length(model))
			return model;
	}
	let cpuinfo = readTextFile('/proc/cpuinfo') || '';
	let lines = split(cpuinfo, '\n');
	for (let offset = 0; offset < length(lines); offset++) {
		let line = lines[offset];
		if (match(lc(line), /^hardware/)) {
			let parts = split(line, ':');
			if (length(parts) > 1)
				return trim(parts[1]);
		}
	}
	return '';
}

function readProcStat() {
	let text = readTextFile('/proc/stat') || '';
	let usage = {};
	let overall = null;
	let lines = split(text, '\n');
	for (let offset = 0; offset < length(lines); offset++) {
		let line = lines[offset];
		if (!match(line, /^cpu/))
			continue;
		let parts = split(trim(line), /\s+/);
		if (length(parts) < 5)
			continue;
		let name = parts[0];
		if (name != 'cpu' && !match(name, /^cpu[0-9]+$/))
			continue;
		let total = 0;
		let idle = 0;
		let numeric = [];
		for (let indexOffset = 1; indexOffset < length(parts); indexOffset++) {
			if (match(parts[indexOffset], /^[0-9]+$/))
				push(numeric, int(parts[indexOffset], 10));
		}
		if (!length(numeric))
			continue;
		for (let valueOffset = 0; valueOffset < length(numeric); valueOffset++) {
			total += numeric[valueOffset];
			if (valueOffset == 3 || valueOffset == 4)
				idle += numeric[valueOffset];
		}
		if (total <= 0)
			continue;
		let percent = (total - idle) * 100.0 / total;
		let textPercent = oneDecimal(percent);
		usage[name] = textPercent;
		if (name == 'cpu')
			overall = +textPercent;
	}
	if (overall == null) {
		for (let offset = 0; offset < length(lines); offset++) {
			if (match(lines[offset], /^cpu[0-9]+/)) {
				let name = split(trim(lines[offset]), /\s+/)[0];
				if (exists(usage, name)) {
					overall = +usage[name];
					break;
				}
			}
		}
	}
	return { usage:usage, overall:overall };
}

function readCpuFreq() {
	let result = {};
	let paths = listGlob('/sys/devices/system/cpu/cpu*');
	for (let offset = 0; offset < length(paths); offset++) {
		let path = paths[offset];
		let name = baseName(path);
		if (!match(name, /^cpu[0-9]+$/))
			continue;
		let base = '/sys/devices/system/cpu/' + name + '/cpufreq';
		let current = readInteger(base + '/scaling_cur_freq');
		let maximum = readInteger(base + '/cpuinfo_max_freq');
		result[name] = {
			cur:int((current == null ? 0 : current) / 1000),
			max:int((maximum == null ? 0 : maximum) / 1000)
		};
	}
	return result;
}

function readMemory() {
	let values = { MemTotal:0, MemAvailable:0, SwapTotal:0, SwapFree:0 };
	let text = readTextFile('/proc/meminfo') || '';
	let lines = split(text, '\n');
	for (let offset = 0; offset < length(lines); offset++) {
		let line = lines[offset];
		let colon = index(line, ':');
		if (colon < 0)
			continue;
		let key = substr(line, 0, colon);
		if (!exists(values, key))
			continue;
		let parts = split(trim(line), /\s+/);
		if (length(parts) > 1 && match(parts[1], /^[0-9]+$/))
			values[key] = int(parts[1], 10);
	}
	let used = values.MemTotal - values.MemAvailable;
	let percent = values.MemTotal > 0 ? used * 100.0 / values.MemTotal : 0.0;
	let percentText = oneDecimal(percent);
	let swapUsed = values.SwapTotal - values.SwapFree;
	let swapPercent = values.SwapTotal > 0 ? swapUsed * 100.0 / values.SwapTotal : 0.0;
	return {
		info:{
			mem_total_kb:values.MemTotal,
			mem_available_kb:values.MemAvailable,
			mem_used_kb:used,
			mem_usage_percent:percentText,
			swap_total_kb:values.SwapTotal,
			swap_free_kb:values.SwapFree,
			swap_used_kb:swapUsed,
			swap_usage_percent:oneDecimal(swapPercent)
		},
		usage_percent:+percentText
	};
}

function readThermal() {
	let excluded = ['chg', 'front', 'frame', 'wcn', 'usb', 'bcl', 'interface', 'skin', 'back'];
	let zones = [];
	let paths = listGlob('/sys/class/thermal/thermal_zone*');
	for (let offset = 0; offset < length(paths); offset++) {
		let path = paths[offset];
		let zoneType = readTrimmed(path + '/type');
		if (zoneType == null || !length(zoneType))
			continue;
		let skip = false;
		for (let indexOffset = 0; indexOffset < length(excluded); indexOffset++) {
			if (index(zoneType, excluded[indexOffset]) >= 0) {
				skip = true;
				break;
			}
		}
		if (skip)
			continue;
		let temp = readInteger(path + '/temp');
		if (temp == null || temp < 0 || temp > 124000)
			continue;
		push(zones, { type:zoneType, temp:temp });
	}
	let maximum = -1;
	for (let offset = 0; offset < length(zones); offset++)
		if (zones[offset].temp > maximum)
			maximum = zones[offset].temp;
	return { max_c:maximum, zones:zones };
}

function readSysfsBattery() {
	let result = {
		percent:null,
		status:null,
		current_uA:null,
		voltage_uV:null
	};
	let paths = listGlob('/sys/class/power_supply/*/type');
	for (let offset = 0; offset < length(paths); offset++) {
		let typePath = paths[offset];
		let type = lc(readTrimmed(typePath) || '');
		let base = parentPath(typePath);
		let capacity = readInteger(base + '/capacity');
		if (capacity != null && type == 'battery') {
			result.percent = capacity;
			result.status = readTrimmed(base + '/status');
			result.current_uA = readInteger(base + '/current_now');
			result.voltage_uV = readInteger(base + '/voltage_now');
			return result;
		}
	}
	let base = '/sys/class/power_supply/battery';
	result.percent = readInteger(base + '/capacity');
	result.status = readTrimmed(base + '/status');
	result.current_uA = readInteger(base + '/current_now');
	result.voltage_uV = readInteger(base + '/voltage_now');
	return result;
}

function readUptime() {
	let raw = readTrimmed('/proc/uptime');
	if (raw == null)
		return -1;
	let parts = split(raw, /\s+/);
	if (!length(parts) || !match(parts[0], /^[0-9]+(\.[0-9]+)?$/))
		return -1;
	return int(+parts[0]);
}

function runStorage() {
	let escaped = replace(STORAGE_PATH, /'/g, "'\\''");
	let command = "df -Pk '" + escaped + "' 2>/dev/null";
	let pipe = null;
	try {
		pipe = fs.popen(command, 'r');
	}
	catch (error) {
		pipe = null;
	}
	if (!pipe)
		return { ok:false, code:'storage_unavailable' };
	let output = '';
	let code = 1;
	try {
		output = pipe.read('all') ?? '';
		code = pipe.close();
	}
	catch (error) {
		return { ok:false, code:'storage_read_failed' };
	}
	if (length(output) > MAX_SOURCE_BYTES)
		return { ok:false, code:'source_too_large' };
	if (code != 0 || type(output) != 'string')
		return { ok:false, code:'storage_unavailable' };
	let lines = split(output, '\n');
	for (let offset = 0; offset < length(lines); offset++) {
		let parts = split(trim(lines[offset]), /\s+/);
		if (length(parts) < 4)
			continue;
		if (!match(parts[1], /^[0-9]+$/) || !match(parts[2], /^[0-9]+$/) ||
		    !match(parts[3], /^[0-9]+$/))
			continue;
		let total = int(parts[1], 10) * 1024;
		let used = int(parts[2], 10) * 1024;
		let available = int(parts[3], 10) * 1024;
		return { ok:true, total:total, used:used, available:available };
	}
	return { ok:false, code:'storage_parse_failed' };
}

function readAttachedUsbDevices() {
	let devices = [];
	let maxSpeed = 0;
	let paths = listGlob('/sys/bus/usb/devices/*/product');
	for (let offset = 0; offset < length(paths); offset++) {
		let productPath = paths[offset];
		let base = parentPath(productPath);
		let entry = baseName(base);
		if (match(entry, /^usb/))
			continue;
		let product = readTrimmed(productPath);
		let rawSpeed = readTrimmed(base + '/speed');
		if (product == null || !length(product) || rawSpeed == null)
			continue;
		let lowered = lc(product);
		if (index(lowered, 'host controller') >= 0 || index(lowered, 'hdrc') >= 0)
			continue;
		let speed = 0;
		if (match(rawSpeed, /^[0-9]+(\.[0-9]+)?$/))
			speed = int(+rawSpeed);
		if (speed > maxSpeed)
			maxSpeed = speed;
		push(devices, { path:entry, product:product, speed:speed });
	}
	for (let offset = 1; offset < length(devices); offset++) {
		let entry = devices[offset];
		let position = offset - 1;
		while (position >= 0 && devices[position].path > entry.path) {
			devices[position + 1] = devices[position];
			position--;
		}
		devices[position + 1] = entry;
	}
	return { max_speed:maxSpeed, devices:devices };
}

function readGadgetSpeed(role) {
	if (role != 'device')
		return 'unknown';
	let labels = {
		'low-speed':'USB 1.0 (1.5Mbps)',
		'full-speed':'USB 1.1 (12Mbps)',
		'high-speed':'USB 2.0 (480Mbps)',
		'super-speed':'USB 3.0 (5Gbps)',
		'super-speed-plus':'USB 3.1 (10Gbps)'
	};
	let paths = listGlob('/sys/class/udc/*/current_speed');
	for (let offset = 0; offset < length(paths); offset++) {
		let raw = readTrimmed(paths[offset]);
		if (raw == null || !length(raw) || raw == 'UNKNOWN')
			continue;
		return exists(labels, raw) ? labels[raw] : raw;
	}
	return 'unknown';
}

function buildBattery(charge, rawBattery) {
	let useCharge = charge.source_ok === true && charge.available === true;
	let capacity = useCharge ? charge.capacity : rawBattery.percent;
	let status = useCharge ? charge.status :
		(rawBattery.status == null ? '' : rawBattery.status);
	let currentMa = null;
	let currentUa = null;
	if (useCharge && (type(charge.current_ma) == 'int' || type(charge.current_ma) == 'double')) {
		currentMa = charge.current_ma;
		currentUa = int(currentMa * 1000);
	}
	else if (rawBattery.current_uA != null) {
		currentUa = rawBattery.current_uA;
		currentMa = rawBattery.current_uA / 1000;
	}
	let loweredStatus = lc(status || '');
	let charging = loweredStatus == 'charging' || loweredStatus == 'full';
	return {
		capacity:capacity == null ? null : capacity,
		status:status || '',
		charging:charging,
		online:useCharge ? charge.online : false,
		current_ma:currentMa,
		current_uA:currentUa,
		voltage_uV:rawBattery.voltage_uV,
		source:useCharge ? charge.source :
			(rawBattery.percent == null ? 'unavailable' : 'sysfs-fallback')
	};
}

function ufiUsbProtocol(usb) {
	if (!usb.source_ok)
		return '';
	let mode = usb.net_mode;
	if (!length(mode))
		mode = usb.net_next;
	if (mode == 'ncm' || mode == 'auto')
		return '0';
	if (mode == 'rndis')
		return '1';
	if (mode == 'ecm')
		return '2';
	return '';
}

function unavailableHotspot(code, detail) {
	return {
		ok:false,
		source:HOTSPOT_SOURCE,
		source_ok:false,
		available:false,
		configured:false,
		enabled:false,
		up:false,
		iface:HOTSPOT_IFACE,
		radio:HOTSPOT_RADIO,
		owner:HOTSPOT_OWNER,
		manager:HOTSPOT_MANAGER,
		ssid:'',
		secured:false,
		hidden:false,
		encryption:'',
		auth_mode:'',
		channel:null,
		band:'',
		freq:null,
		qr_revision:null,
		clients_known:false,
		client_count:null,
		error:code || 'hotspot_unavailable',
		detail:detail || ''
	};
}

function normalizeHotspotChannel(value) {
	if (value == null)
		return { valid:true, value:null };
	if (type(value) == 'int' && value > 0 && value <= 999)
		return { valid:true, value:'' + value };
	if (type(value) == 'string') {
		let cleaned = trim(value);
		if (match(cleaned, /^[0-9]{1,3}$/) && int(cleaned, 10) > 0 && int(cleaned, 10) <= 999)
			return { valid:true, value:cleaned };
	}
	return { valid:false, value:null };
}

function normalizeHotspotBand(value) {
	if (value == null)
		return { valid:true, value:'' };
	if (type(value) != 'string')
		return { valid:false, value:'' };
	let cleaned = trim(value);
	let lowered = lc(cleaned);
	if (!length(cleaned))
		return { valid:true, value:'' };
	if (lowered == '2g' || lowered == '2.4g' || lowered == '24g')
		return { valid:true, value:'2G' };
	if (lowered == '5g' || lowered == '5ghz')
		return { valid:true, value:'5G' };
	return { valid:false, value:'' };
}

function hotspotBandFallback(channel, freq) {
	if (channel != null && match('' + channel, /^[0-9]+$/))
		return int(channel, 10) <= 14 ? '2G' : '5G';
	if (type(freq) == 'int' || type(freq) == 'double') {
		if (freq >= 5000)
			return '5G';
		if (freq >= 2400)
			return '2G';
	}
	return '';
}

function hotspotContractInvalid(errors, detail) {
	addProblem(errors, 'hotspot-owner', 'hotspot_contract_invalid', detail);
	return unavailableHotspot('hotspot_contract_invalid', detail);
}

function readHotspotState(errors) {
	let state = null;
	try {
		state = hotspot.snapshot(cursor());
	}
	catch (error) {
		state = null;
	}
	if (type(state) != 'object' || state == null || type(state) == 'array') {
		addProblem(errors, 'hotspot-owner', 'hotspot_unavailable',
			'标准 UCI 热点状态不可读');
		return unavailableHotspot('hotspot_unavailable',
			'标准 UCI 热点状态不可读');
	}
	if (type(state.available) != 'bool')
		return hotspotContractInvalid(errors, '热点 available 字段无效');
	if (state.available !== true) {
		let detail = '热点配置不可读';
		if (state.error != null) {
			if (type(state.error) != 'string')
				return hotspotContractInvalid(errors, '热点错误字段无效');
			detail = cleanText(state.error, 160);
			if (!length(detail))
				detail = '热点配置不可读';
		}
		addProblem(errors, 'hotspot-owner', 'hotspot_unavailable', detail);
		return unavailableHotspot('hotspot_unavailable', detail);
	}
	let boolean_fields = [
		'configured', 'enabled', 'up', 'secured', 'hidden', 'clients_known'
	];
	for (let offset = 0; offset < length(boolean_fields); offset++) {
		let name = boolean_fields[offset];
		if (type(state[name]) != 'bool')
			return hotspotContractInvalid(errors,
				'热点布尔字段无效: ' + name);
	}
	let text_fields = ['iface', 'radio', 'owner', 'manager', 'ssid', 'encryption'];
	for (let offset = 0; offset < length(text_fields); offset++) {
		let name = text_fields[offset];
		if (type(state[name]) != 'string' || !length(state[name]) ||
		    hasControl(state[name]))
			return hotspotContractInvalid(errors,
				'热点文本字段无效: ' + name);
	}
	if (state.iface != HOTSPOT_IFACE || state.radio != HOTSPOT_RADIO ||
	    !validHotspotOwner(state.owner) || state.manager != HOTSPOT_MANAGER)
		return hotspotContractInvalid(errors, '热点标准 UCI 合同不一致');
	if (state.enabled !== state.up)
		return hotspotContractInvalid(errors, '热点 enabled 与 up 不一致');
	let ssid = cleanText(state.ssid, 32);
	if (!length(ssid))
		return hotspotContractInvalid(errors, '热点名称字段无效');

	let channel = normalizeHotspotChannel(state.channel);
	if (!channel.valid)
		return hotspotContractInvalid(errors, '热点信道字段无效');
	let band = normalizeHotspotBand(state.band);
	if (!band.valid)
		return hotspotContractInvalid(errors, '热点频段字段无效');
	let freq = null;
	if (state.freq != null) {
		if ((type(state.freq) != 'int' && type(state.freq) != 'double') ||
		    state.freq <= 0 || state.freq > 100000)
			return hotspotContractInvalid(errors, '热点频率字段无效');
		freq = state.freq;
	}
	let qrRevision = null;
	if (state.qr_revision != null) {
		if (type(state.qr_revision) != 'string' ||
		    !length(state.qr_revision) || length(state.qr_revision) > 128 ||
		    hasControl(state.qr_revision))
			return hotspotContractInvalid(errors, '热点二维码版本字段无效');
		qrRevision = state.qr_revision;
	}
	let ownerError = '';
	if (state.error != null) {
		if (type(state.error) != 'string')
			return hotspotContractInvalid(errors, '热点错误字段无效');
		if (length(state.error)) {
			ownerError = cleanText(state.error, 160);
			if (!length(ownerError))
				return hotspotContractInvalid(errors, '热点错误字段无效');
		}
	}

	let clientsKnown = false;
	let clientCount = null;
	if (type(state.clients) != 'array')
		return hotspotContractInvalid(errors, '热点客户端字段无效');
	if (state.up === true && state.clients_known === true) {
		let valid = true;
		let seen = {};
		let count = 0;
		for (let offset = 0; offset < length(state.clients); offset++) {
			let item = state.clients[offset];
			if (type(item) != 'object' || item == null || type(item) == 'array') {
				valid = false;
				break;
			}
			let mac = type(item.mac) == 'string' ? lc(trim(item.mac)) : '';
			// libucode's regex parser rejects non-capturing groups. Keep
			// the equivalent MAC expression portable across target ucode.
			if (!match(mac, /^[0-9a-f][0-9a-f](:[0-9a-f][0-9a-f]){5}$/) ||
			    item.via != 'wifi') {
				valid = false;
				break;
			}
			if (!exists(seen, mac)) {
				seen[mac] = true;
				count++;
			}
		}
		if (valid) {
			clientsKnown = true;
			clientCount = count;
		}
	}

	let effectiveBand = length(band.value) ? band.value :
		hotspotBandFallback(channel.value, freq);
	if (length(ownerError)) {
		addProblem(errors, 'hotspot-owner', 'hotspot_reported_error', ownerError);
	}
	return {
		ok:true,
		source:HOTSPOT_SOURCE,
		source_ok:true,
		available:true,
		configured:state.configured,
		enabled:state.enabled,
		up:state.up,
		iface:state.iface,
		radio:state.radio,
		owner:state.owner,
		manager:state.manager,
		ssid:ssid,
		secured:state.secured,
		hidden:state.hidden,
		encryption:state.secured ? 'psk2' : 'none',
		auth_mode:state.secured ? 'WPA2PSK' : 'OPEN',
		channel:channel.value,
		band:effectiveBand,
		freq:freq,
		qr_revision:qrRevision,
		clients_known:clientsKnown,
		client_count:clientCount,
		error:'',
		detail:ownerError
	};
}

function buildSnapshot() {
	let errors = [];
	let sources = {};

	let e5Charge = readChargeSource('e5-charge', errors);
	sources['e5-charge'] = e5Charge.record;

	let charge = null;
	if (e5Charge.valid)
		charge = e5Charge.value;
	else
		charge = unavailableCharge('charge_unavailable', 'e5-charge 状态来源不可用');
	charge.limit = {
		enabled:charge.enabled,
		stopped:charge.stopped,
		paused:charge.paused,
		full_once:charge.full_once,
		active:charge.available && (charge.stopped || charge.paused),
		policy_permits_charge:charge.available &&
			(charge.enabled || charge.full_once) &&
			!charge.stopped && !charge.paused,
		reason:charge.reason,
		start:charge.start,
		stop:charge.stop
	};

	let usb = readUsbState(errors);
	sources['device-usb'] = usb.source_ok ?
		sourceOk() : sourceFail(usb.error || 'usb_unavailable', 'USB 状态不可用');

	let boot = readBootState(errors);
	sources['nx-boot'] = boot.source_ok ?
		sourceOk() : sourceFail(boot.error || 'boot_unavailable', '启动兼容状态不可用');

	let hotspot = readHotspotState(errors);
	sources['hotspot-owner'] = hotspot.source_ok ?
		sourceOk() : sourceFail(hotspot.error || 'hotspot_unavailable', '标准 UCI 热点状态不可用');

	let selinux = readSelinuxStatus();
	sources.selinux = {
		ok:true,
		state:selinux.state,
		error:'',
		detail:selinux.source
	};

	let rawBattery = readSysfsBattery();
	let battery = buildBattery(charge, rawBattery);
	let thermal = readThermal();
	let cpuUsage = readProcStat();
	let memory = readMemory();
	let storage = runStorage();
	let attachedUsb = readAttachedUsbDevices();
	let typecMode = usb.role == 'device' ? 'gadget' :
		(usb.role == 'host' ? 'host' : 'unknown');
	let gadgetSpeed = readGadgetSpeed(usb.role);

	if (storage.ok) {
		sources.storage = sourceOk();
	}
	else {
		sources.storage = sourceFail(storage.code, '设备存储信息不可用');
		addProblem(errors, 'device-storage', storage.code, '设备存储信息不可用');
	}
	sources.device = sourceOk();

	let detectedModel = readModel();
	let displayModel = length(detectedModel) ? detectedModel : 'linux';
	let uptime = readUptime();
	let device = {
		model:displayModel,
		battery:battery,
		thermal:thermal,
		cpu:{
			usage_percent:cpuUsage.overall,
			usage_basis:'since_boot',
			usage_info:cpuUsage.usage,
			freq:readCpuFreq()
		},
		memory:memory,
		storage:{
			available:storage.ok ? storage.available : null,
			used:storage.ok ? storage.used : null,
			total:storage.ok ? storage.total : null,
			ok:storage.ok
		},
		uptime_seconds:uptime
	};

	let baseDeviceInfo = {
		app_ver:'',
		app_ver_code:'',
		model:displayModel,
		battery:'' + (battery.capacity == null ? -1 : battery.capacity),
		daily_data:null,
		monthly_data:null,
		internal_available_storage:device.storage.available,
		internal_used_storage:device.storage.used,
		internal_total_storage:device.storage.total,
		external_total_storage:0,
		external_used_storage:0,
		external_available_storage:0,
		cpu_temp_list:thermal.zones,
		cpu_temp:thermal.max_c,
		client_ip:'',
		cpu_usage:cpuUsage.overall,
		mem_usage:memory.usage_percent,
		cpuFreqInfo:device.cpu.freq,
		cpuUsageInfo:cpuUsage.usage,
		memInfo:memory.info,
		current_now:battery.current_uA == null ? -1 : battery.current_uA,
		voltage_now:battery.voltage_uV == null ? -1 : battery.voltage_uV,
		is_reached_data_flow_limit:null,
		uptime:uptime,
		modem:null
	};

	let ufi = {
		baseDeviceInfo:baseDeviceInfo,
		usb_status:{
			maxSpeed:attachedUsb.max_speed,
			details:{
				typec_mode:typecMode,
				gadget_speed:gadgetSpeed,
				devices:attachedUsb.devices
			}
		},
		selinux:{ selinux:selinux.status },
		fields:{
			battery_value:battery.capacity == null ? -1 : battery.capacity,
			battery_vol_percent:battery.capacity == null ? -1 : battery.capacity,
			battery_charging:battery.charging ? '1' : '0',
			battery_status:battery.status,
			usb_port_switch:typecMode == 'gadget' ? '1' : '0',
			usb_network_protocal:ufiUsbProtocol(usb),
			WiFiModuleSwitch:hotspot.up ? '1' : '0'
		}
	};

	return {
		schema:SCHEMA,
		contract_version:1,
		read_only:true,
		ok:length(errors) == 0,
		partial:length(errors) > 0,
		device:device,
		usb:usb,
		charge:charge,
		boot:boot,
		hotspot:hotspot,
		selinux:selinux,
		ufi:ufi,
		sources:sources,
		errors:errors
	};
}

try {
	print(sprintf('%J\n', buildSnapshot()));
}
catch (error) {
	print(sprintf('%J\n', {
		schema:SCHEMA,
		contract_version:1,
		read_only:true,
		ok:false,
		partial:true,
		error:'aggregate_failed'
	}));
}
