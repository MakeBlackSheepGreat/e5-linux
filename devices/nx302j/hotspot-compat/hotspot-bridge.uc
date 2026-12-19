#!/usr/bin/ucode
// NX302J_UFI_HOTSPOT_BRIDGE_V1
// Fixed stdin/stdout bridge from UFI-TOOLS to the NX302J hotspot adapter.
// It passes secrets over stdin only and never exposes a network endpoint.
'use strict';

import * as fs from 'fs';
import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';

const MAX_INPUT = 32768;
const FALLBACK_ERROR = 'NX302J 热点操作失败';
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function reply(value) {
    print(sprintf('%J\n', value));
}

function whole(value, expression) {
    let matched = match(value, expression);
    return matched && matched[0] === value ? matched : null;
}

function fail(error) {
    reply({ ok: false, error: error });
}

function has_control(value) {
    for (let offset = 0; offset < length(value); offset++) {
        let code = ord(value, offset);
        if (code < 32 || code == 127)
            return true;
    }
    return false;
}

function decode_base64(text) {
    if (type(text) != 'string' || !length(text) || length(text) % 4 != 0 ||
        !whole(text, /^([A-Za-z0-9+\/]{4})*([A-Za-z0-9+\/]{2}==|[A-Za-z0-9+\/]{3}=)?$/))
        return null;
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
    return output;
}

function safe_error(value, form) {
    if (type(value) != 'string' || !length(value) || length(value) > 200 || has_control(value))
        return FALLBACK_ERROR;
    if (type(form) == 'object' && form != null) {
        let password = form.Password;
        if (type(password) == 'string' && length(password)) {
            if (index(value, password) >= 0)
                return FALLBACK_ERROR;
            let decoded = decode_base64(password);
            if (type(decoded) == 'string' && length(decoded) && index(value, decoded) >= 0)
                return FALLBACK_ERROR;
        }
    }
    return value;
}

function dispatch() {
    let raw = fs.stdin.read('all') ?? '';
    if (!length(raw) || length(raw) > MAX_INPUT || index(raw, '\u0000') >= 0) {
        fail('NX302J 热点兼容层收到无效请求');
        return;
    }

    let request;
    try {
        request = json(raw);
    }
    catch (error) {
        fail('NX302J 热点兼容层收到无效请求');
        return;
    }
    if (type(request) != 'object' || request == null) {
        fail('NX302J 热点兼容层收到无效请求');
        return;
    }

    if (request.op == 'fields') {
        let fields = hotspot.ufi_fields(null);
        if (type(fields) != 'object' || fields == null ||
            type(fields.WiFiModuleSwitch) != 'string' ||
            type(fields.ResponseList) != 'array') {
            fail('NX302J 热点状态读取失败');
            return;
        }
        reply({ ok: true, data: fields });
        return;
    }

    if (request.op == 'action') {
        let form = request.form;
        if (type(form) != 'object' || form == null || type(form) == 'array') {
            fail('NX302J 热点操作参数无效');
            return;
        }
        let result = hotspot.ufi_action(null, form);
        if (type(result) != 'object' || result == null) {
            fail(FALLBACK_ERROR);
            return;
        }
        if (result.ok === true) {
            reply({ ok: true, data: { result: 'success' } });
            return;
        }
        fail(safe_error(result.error, form));
        return;
    }

    fail('NX302J 热点兼容层收到无效请求');
}

try {
    dispatch();
}
catch (error) {
    fail('NX302J 热点兼容层执行失败');
}
