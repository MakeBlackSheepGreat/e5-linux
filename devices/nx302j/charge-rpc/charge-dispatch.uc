#!/usr/bin/ucode
'use strict';
const fs = require('fs');
const methods = /* METHODS */{};
const CLI = '/usr/libexec/e5-charge-cli.uc';
const LOCK = '/run/e5-charge.lock';

function reply(value) { print(sprintf('%J\n', value)); }

function whole(s, re) {
    let m = match(s, re);
    return m && m[0] == '' + s;
}

function decimal(value) {
    return (type(value) == 'int' || type(value) == 'string') &&
        whole('' + value, /^[0-9]{1,3}$/);
}

function bounded(value, low, high) {
    if (!decimal(value) || int(value) < low || int(value) > high)
        die('charge_invalid');
    return int(value);
}

function configure(data) {
    if (!exists(data, 'enabled') || !exists(data, 'start') || !exists(data, 'stop'))
        die('charge_invalid');
    let enabled = bounded(data.enabled, 0, 1);
    let start = bounded(data.start, 20, 95);
    let stop = bounded(data.stop, 50, 100);
    if (start >= stop) die('charge_threshold_order');
    let command = 'configure ' + enabled + ' ' + start + ' ' + stop;
    // Ucode compares the number 0 equal to the empty string.  Reject only
    // an actually empty string so integer 0 reaches the native controller.
    let power_on = data.power_on;
    if (exists(data, 'power_on') && power_on != null &&
        (type(power_on) != 'string' || power_on != ''))
        command += ' ' + bounded(data.power_on, 0, 1);
    return command;
}

function dispatch() {
    let op = ARGV[0], action = ARGV[1];
    if (op == 'list' && !action) return methods;
    if (op != 'call' || !action || !exists(methods, action)) die('charge_invalid');
    let data = json(fs.stdin.read('all') || '{}');
    if (type(data) != 'object') die('charge_invalid');
    let command;
    if (action == 'get') command = 'get';
    else if (action == 'configure') command = configure(data);
    else if (action == 'full_once') command = 'set full_once 1';
    else if (action == 'pause') command = 'set paused 1';
    else if (action == 'resume') command = 'set paused 0';
    else die('charge_invalid');
    // Reads do not need the writer lock. The controller itself owns all
    // policy and hardware transitions.
    let locked = action != 'get';
    let p = fs.popen((locked ? '/usr/bin/flock -n ' + LOCK + ' ' : '') +
        '/usr/bin/ucode ' + CLI + ' ' + command, 'r');
    if (!p) return {ok:false, error:'charge_unavailable'};
    let output = p.read('all'), code = p.close();
    if (!output)
        return {ok:false, error:(locked && code == 1) ? 'charge_busy' : 'charge_unavailable'};
    let result;
    try { result = json(output); } catch (e) { return {ok:false, error:'charge_unavailable'}; }
    if (type(result) != 'object') return {ok:false, error:'charge_unavailable'};
    return result;
}

try {
    reply(dispatch());
} catch (e) {
    let message = '' + (e?.message || e);
    let found = match(message, /^(charge_invalid|charge_threshold_order|charge_unavailable)$/);
    reply({ok:false, error:(found && found[0]) || 'charge_invalid'});
}
