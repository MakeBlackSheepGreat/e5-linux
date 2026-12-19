#!/usr/bin/ucode
// NX302J_HOTSPOT_RPC_V1
// Local rpcd adapter for the single hotspot contract. It never returns a PSK.
'use strict';

import * as fs from 'fs';
import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';

const MAX_INPUT = 16384;

function emit(value) {
    printf('%J\n', value);
}

function failure(error) {
    emit({ ok: false, error: error });
}

function request() {
    let raw = fs.readfile('/dev/stdin') ?? '';
    if (!length(raw) || length(raw) > MAX_INPUT || index(raw, '\u0000') >= 0)
        return null;
    try {
        let value = json(raw);
        return type(value) == 'object' && value != null && type(value) != 'array'
            ? value : null;
    }
    catch (error) {
        return null;
    }
}

function list_methods() {
    emit({
        status: {},
        set: { enabled: false },
        update: { ssid: 'String', password: 'String' }
    });
}

function call_status() {
    emit(hotspot.snapshot(null));
}

function call_set() {
    let input = request();
    if (input == null || length(keys(input)) != 1 || !exists(input, 'enabled') ||
        type(input.enabled) != 'bool') {
        failure('热点开关参数无效');
        return;
    }
    emit(hotspot.set(null, input.enabled));
}

function call_update() {
    let input = request();
    if (input == null) {
        failure('热点更新参数无效');
        return;
    }
    emit(hotspot.update(null, input));
}

const mode = ARGV[0] || '';
if (mode == 'list') {
    list_methods();
}
else if (mode == 'call' && ARGV[1] == 'status') {
    call_status();
}
else if (mode == 'call' && ARGV[1] == 'set') {
    call_set();
}
else if (mode == 'call' && ARGV[1] == 'update') {
    call_update();
}
else {
    failure('不支持的热点服务方法');
    exit(2);
}
