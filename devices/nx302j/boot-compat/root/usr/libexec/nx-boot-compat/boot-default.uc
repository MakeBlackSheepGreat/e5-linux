#!/usr/bin/ucode
'use strict';

// One-shot 60-second deadline carried over from the Changxing 60 public
// unisoc-boot-default implementation. NX startup runs this as a standalone
// ucode script through the S99 boot integration.

import * as fs from 'fs';
import * as uloop from 'uloop';

const helper = getenv('NX_BOOT_HELPER') || '/usr/libexec/nx-boot-compat/nx-next-boot';
const config = getenv('NX_BOOT_CONF') || '/etc/e5linux/default-boot';
const cmdline = getenv('NX_BOOT_CMDLINE') || '/proc/cmdline';
const uptime_path = getenv('NX_BOOT_UPTIME') || '/proc/uptime';
const profile_path = getenv('NX_BOOT_PROFILE') || '/etc/e5/device-profile';
const charge_state_path = getenv('NX_BOOT_CHARGE_STATE') || '/run/e5-charge.json';
const manual_path = getenv('NX_BOOT_MANUAL') || '/run/openwrt-boot-manual';
const failsafe_path = getenv('NX_BOOT_FAILSAFE') || '/tmp/.failsafe';

function trim_line(value) {
	return replace(value || '', /[\r\n]+$/, '');
}

function delay_ms(uptime, after_charging) {
	if (after_charging || (type(uptime) != 'double' && type(uptime) != 'int') || uptime < 0)
		return 60000;
	return max(0, 60000 - int(uptime * 1000));
}

function charger_boot(command_line) {
	return !!match(command_line,
		/(?:^|[ \t\r\n])(?:sprdboot|androidboot)\.mode=charger(?:[ \t\r\n]|$)/);
}

function external_power(command_line) {
	if (charger_boot(command_line))
		return true;
	const charge_state = fs.readfile(charge_state_path) || '';
	return !!match(charge_state, /"online"[ \t]*:[ \t]*true/);
}

const profile = trim_line(fs.readfile(profile_path) || '');
const state = trim_line(fs.readfile(config) || '');
const command_line = fs.readfile(cmdline) || '';
const trial_image = match(' ' + command_line + ' ', / e5\.openwrt=/);
if (profile != 'nx302j' || state == 'linux' || state == 'openwrt' ||
    (state != '' && state != 'android') ||
    trial_image || fs.stat(failsafe_path) || fs.stat(manual_path))
	exit(0);

const uptime_text = split(trim_line(fs.readfile(uptime_path) || ''), ' ')[0];
const uptime = uptime_text == '' ? null : +uptime_text;
const delay = delay_ms(uptime, external_power(command_line));

uloop.init();
let child = null;
const deadline = uloop.timer(delay, function() {
	child = uloop.process(helper, ['--auto-default'], null, function(code) {
		if (code)
			warn('nx-boot-default: automatic default change failed; previous choice retained\n');
		child = null;
		uloop.end();
	});
	if (!child) {
		warn('nx-boot-default: cannot start boot adapter\n');
		uloop.end();
	}
});
uloop.run();
