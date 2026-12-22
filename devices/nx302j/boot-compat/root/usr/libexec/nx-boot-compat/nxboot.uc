#!/usr/bin/ucode
'use strict';

// rpcd compatibility object for NX302J boot selection. This adapter only
// validates requests and delegates transactional misc changes to
// nx-next-boot. It never calls reboot, poweroff, fastboot or slot commands.

import * as fs from 'fs';

const helper = getenv('NX_BOOT_HELPER') || '/opt/e5/e5-next-boot';
const ops = {
	default_openwrt: 'default-openwrt',
	android_once: 'android-once',
	android_switch: 'android-switch',
};

const LINUX_HEX = '5f61000042434142010200002f009e00000000000000000000000000fea6e768';
const LINUX_CONSUMED_HEX = '5f61000042434142010200001f009e000000000000000000000000001de3ff99';
const LINUX_LEGACY_HEX = '5f61000042434142010200002f001e000000000000000000000000001c4994eb';
const LINUX_LEGACY_CONSUMED_HEX = '5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a';
const ANDROID_HEX = '5f62000042434142010200001e009f0000000000000000000000000039be0c19';
const ANDROID_CONSUMED_HEX = '5f62000042434142010200001e008f000000000000000000000000005582be7f';
const ANDROID_LEGACY_HEX = '5f62000042434142010200009e009f00000000000000000000000000cd53f145';

function quote(value) {
	return "'" + replace(value, /'/g, "'\\''") + "'";
}

function allowed(value, values) {
	return length(values) == 2 &&
	       (value === values[0] || value === values[1]);
}

function run(args) {
	const child = fs.popen(quote(helper) + ' ' + args + ' 2>&1', 'r');
	const output = child ? child.read('all') : '';
	const code = child ? child.close() : 1;
	return { code, output };
}

function failure(op, error, detail) {
	return {
		ok: 0,
		op,
		error,
		detail,
		reboot_scheduled: false
	};
}

function helper_failure(op, output) {
	const text = output || '';
	let parsed = null;
	try {
		parsed = json(text);
	} catch (e) {
		parsed = null;
	}
	if ((parsed && type(parsed) == 'object' &&
	     (parsed.error == 'unexpected_control' ||
	      parsed.warning == 'unexpected_control')) ||
	    index(text, '"warning":"unexpected_control"') >= 0)
		return failure(op, 'boot control failed',
		               '启动控制记录不属于 NX302J 安全模板，未写入');
	let detail = '启动控制失败，请重试';
	if (index(text, 'rollback failed') >= 0)
		detail = '启动控制回退失败，请检查启动设置';
	else if (index(text, 'boot control busy') >= 0)
		detail = '启动控制正忙，请稍后重试';
	else if (index(text, 'misc verify failed') >= 0)
		detail = '启动控制回读校验失败';
	else if (index(text, 'misc sync failed') >= 0)
		detail = '启动控制同步失败，未能确认已持久化';
	else if (index(text, 'misc read failed') >= 0)
		detail = '读取启动控制失败，未写入';
	else if (index(text, 'misc control read failed') >= 0)
		detail = '读取启动控制记录失败，未写入';
	else if (index(text, 'misc target unavailable') >= 0)
		detail = '未找到可用的 misc 目标，未写入';
	else if (index(text, 'manual selection marker unavailable') >= 0)
		detail = '无法记录本次手动选择，未写入';
	else if (index(text, 'boot intent persistence failed') >= 0)
		detail = '默认启动意图保存失败，已尝试回退';
	else if (index(text, 'boot intent backup failed') >= 0)
		detail = '备份默认启动意图失败，未写入';
	else if (index(text, 'boot intent preparation failed') >= 0)
		detail = '准备默认启动意图失败，未写入';
	else if (index(text, 'boot control preparation failed') >= 0)
		detail = '启动控制记录准备失败，未写入';
	else if (index(text, 'transaction setup failed') >= 0 ||
	         index(text, 'status setup failed') >= 0)
		detail = '启动控制临时文件不可用，未写入';
	else if (index(text, 'boot control lock unavailable') >= 0)
		detail = '启动控制锁不可用，未写入';
	else if (index(text, 'runtime directory unavailable') >= 0)
		detail = '启动控制运行时目录不可用，未写入';
	else if (index(text, 'android once cleanup failed') >= 0 &&
	         index(text, 'persistent default is Android') >= 0)
		detail = '默认 Android 已保存，但清理 Android 单次请求标记失败，请重试';
	else if (index(text, 'android once cleanup failed') >= 0 &&
	         index(text, 'persistent default is OpenWrt') >= 0)
		detail = '默认 OpenWrt 已保存，但清理 Android 单次请求标记失败，请重试';
	else if (index(text, 'android once cleanup failed') >= 0 ||
	         index(text, 'android once recovery cleanup failed') >= 0)
		detail = '清理 Android 单次请求标记失败，请重试';
	else if (index(text, 'android once persistence failed') >= 0)
		detail = '保存 Android 单次请求失败，已尝试回退';
	else if (index(text, 'android once is pending') >= 0 ||
	         index(text, 'android once is already pending') >= 0)
		detail = '已存在待执行的 Android 单次请求，本次未重复写入；可刷新状态，或选择“默认启动 OpenWrt”取消该请求';
	else if (index(text, 'persistent default is not OpenWrt') >= 0)
		detail = '当前持久默认不是 OpenWrt，不能创建单次 Android 请求';
	else if (index(text, 'never the default boot') >= 0)
		detail = '试运行镜像不能设为默认启动';
	else if (index(text, 'unexpected NX302J boot control') >= 0)
		detail = '启动控制记录不属于 NX302J 安全模板，未写入';
	else if (index(text, 'invalid fixed NX302J boot control template') >= 0 ||
	         index(text, 'invalid boot control block size') >= 0)
		detail = '自身启动控制模板校验失败，未写入';
	else if (index(text, 'misc write failed') >= 0)
		detail = '启动控制写入失败，已尝试回退';
	return failure(op, 'boot control failed', detail);
}

function common_contract_error(result) {
	if (result.ok !== 1)
		return 'boot helper success claim rejected';
	if (result.helper_schema !== 'nx302j-boot-helper-v1')
		return 'boot helper schema mismatch';
	if (result.linux_slot !== 'a' || result.android_slot !== 'b')
		return 'boot helper slot contract mismatch';
	if (result.linux_successful !== false)
		return 'boot helper linux success claim rejected';
	if (result.android_b_preserved !== true)
		return 'boot helper Android fallback claim rejected';
	if (result.bounded_trial_required !== true)
		return 'boot helper bounded trial claim rejected';
	if (result.automatic_return !== false)
		return 'boot helper automatic return claim rejected';
	if (result.reboot_scheduled !== false)
		return 'boot helper reboot scheduling rejected';
	return null;
}

function status_contract_error(result) {
	if (result.profile !== 'nx302j')
		return 'boot helper status contract mismatch';
	if ((result.default === 'openwrt' && result.default_intent !== 'linux') ||
	    (result.default === 'android' && result.default_intent !== 'android') ||
	    (result.default !== 'openwrt' && result.default !== 'android'))
		return 'boot helper status contract mismatch';
	if (!allowed(result.next_boot, ['openwrt', 'android']))
		return 'boot helper status contract mismatch';
	if (result.android_b_preserved !== true)
		return 'boot helper Android fallback claim rejected';
	if (result.control_hex === LINUX_HEX ||
	    result.control_hex === LINUX_LEGACY_HEX) {
		if (result.next_boot !== 'openwrt' || result.warning !== 'none')
			return 'boot helper control contract mismatch';
	}
	else if (result.control_hex === LINUX_CONSUMED_HEX ||
	         result.control_hex === LINUX_LEGACY_CONSUMED_HEX) {
		if (result.next_boot !== 'android' || result.warning !== 'linux_trial_consumed')
			return 'boot helper control contract mismatch';
	}
	else if (result.control_hex === ANDROID_HEX ||
	         result.control_hex === ANDROID_CONSUMED_HEX) {
		if (result.next_boot !== 'android' || result.warning !== 'none')
			return 'boot helper control contract mismatch';
	}
	else if (result.control_hex === ANDROID_LEGACY_HEX) {
		if (result.next_boot !== 'android' ||
		    result.warning !== 'legacy_android_a_success_bit')
			return 'boot helper control contract mismatch';
	}
	else {
		return 'boot helper control contract mismatch';
	}
	if (type(result.pending_android_once) !== 'bool')
		return 'boot helper Android once pending invalid';
	if (result.pending_android_once === true) {
		const android_control = result.control_hex === ANDROID_HEX ||
		                       result.control_hex === ANDROID_CONSUMED_HEX ||
		                       result.control_hex === ANDROID_LEGACY_HEX;
		if (result.default !== 'openwrt' ||
		    result.default_intent !== 'linux' ||
		    result.next_boot !== 'android' ||
		    !android_control ||
		    result.return_contract !== 'android_handoff_required')
			return 'boot helper Android once contract mismatch';
	}
	else if (result.return_contract !== 'not_applicable') {
		return 'boot helper Android once contract mismatch';
	}
	if (result.android_once_upstream_equivalent !== 'android_switch')
		return 'boot helper Android once contract mismatch';
	if (type(result.capabilities) !== 'object')
		return 'boot helper capability contract rejected';
	const capabilities = result.capabilities;
	if (capabilities.default_openwrt !== true ||
	    capabilities.android_switch !== true ||
	    capabilities.android_once_handoff !== true ||
	    capabilities.rearm !== true ||
	    capabilities.auto_default !== true)
		return 'boot helper capability contract rejected';
	if (capabilities.android_once_automatic_return !== false)
		return 'boot helper automatic return claim rejected';
	if (capabilities.reboot_scheduling !== false)
		return 'boot helper reboot scheduling rejected';
	if (capabilities.linux_success_marking !== false)
		return 'boot helper linux success claim rejected';
	const expected_reboot =
		result.pending_android_once === true ||
		(result.next_boot === 'openwrt' && result.default === 'android') ||
		(result.next_boot === 'android' && result.default === 'openwrt');
	if (type(result.reboot_required) !== 'bool' ||
	    result.reboot_required !== expected_reboot)
		return 'boot helper reboot requirement contract mismatch';
	return null;
}

function act_contract_error(result, op) {
	if (result.op !== op)
		return 'boot helper operation contract mismatch';
	if (type(result.reboot_required) !== 'bool')
		return 'boot helper reboot requirement contract mismatch';
	if (op == 'default_openwrt') {
		if (result.upstream_operation !== 'linux' ||
		    result.persistent_default !== 'openwrt' ||
		    result.next_boot !== 'openwrt' ||
		    result.reboot_required !== false)
			return 'boot helper default contract mismatch';
	}
	else if (op == 'android_switch') {
		if (result.upstream_operation !== 'android' ||
		    result.persistent_default !== 'android' ||
		    result.next_boot !== 'android' ||
		    result.reboot_required !== true)
			return 'boot helper Android contract mismatch';
	}
	else if (op == 'android_once') {
		if (result.upstream_operation !== 'android' ||
		    result.persistent_default !== 'openwrt' ||
		    result.next_boot !== 'android' ||
		    result.one_shot !== true ||
		    result.return_contract !== 'android_handoff_required' ||
		    result.upstream_equivalent !== 'android_switch' ||
		    result.reboot_required !== true)
			return 'boot helper Android once contract mismatch';
	}
	else {
		return 'boot helper operation contract mismatch';
	}
	return null;
}

function contract_error(result, op) {
	const common = common_contract_error(result);
	if (common != null)
		return common;
	if (op == 'status')
		return status_contract_error(result);
	return act_contract_error(result, op);
}

function emit_helper(result, op) {
	if (result.code == 0) {
		let parsed = null;
		try {
			parsed = json(result.output);
		} catch (e) {
			parsed = null;
		}
		if (parsed && type(parsed) == 'object') {
			const problem = contract_error(parsed, op);
			if (problem == null)
				return parsed;
			return failure(op, 'invalid boot helper reply', problem);
		}
		return failure(op, 'invalid boot helper reply',
		               'boot helper output is not a JSON object');
	}
	return helper_failure(op, result.output);
}

function list_methods() {
	// Executable rpcd plugins use JSON prototype values. The upstream e5-cpu
	// plugin uses persist:true the same way; false declares a Boolean arg.
	printf('%J\n', {
		status: {},
		act: { op: 'String', confirm: false }
	});
}

function call_status() {
	const result = run('status --json');
	printf('%J\n', emit_helper(result, 'status'));
}

function call_act() {
	let input = null;
	try {
		input = json(fs.readfile('/dev/stdin'));
	} catch (e) {
		input = null;
	}
	if (!input || type(input) != 'object') {
		printf('%J\n', failure('', 'invalid request',
		                       '请求必须是 JSON 对象'));
		return;
	}
	const op = input.op;
	if (!op || type(op) != 'string' || !exists(ops, op)) {
		printf('%J\n', failure(type(op) == 'string' ? op : '',
		                       'unknown operation',
		                       '只允许 default_openwrt、android_once、android_switch'));
		return;
	}
	if (input.confirm !== true) {
		printf('%J\n', failure(op, 'confirmation required',
		                       '写操作必须显式传入布尔值 confirm:true'));
		return;
	}
	const result = run(ops[op]);
	printf('%J\n', emit_helper(result, op));
}

const mode = ARGV[0] || '';
if (mode == 'list') {
	list_methods();
} else if (mode == 'call' && ARGV[1] == 'status') {
	call_status();
} else if (mode == 'call' && ARGV[1] == 'act') {
	call_act();
} else {
	printf('%J\n', { error: 'usage: nxboot list|call status|call act' });
	exit(2);
}
