'use strict';

// NX302J_E5STATUS_COMPAT_V1
// Public schema: e5-linux e12e6b0 e5status.uc.
// Data source: the same mu300.dash module used by mu300status.uc.
import * as fs from 'fs';
import { cursor } from 'uci';
import * as dash from 'mu300.dash';

function exists(path) {
    try {
        return fs.stat(path) != null;
    }
    catch (error) {
        return false;
    }
}

function readFile(path) {
    let value = fs.readfile(path);
    return value == null ? '' : trim(value);
}

function validSlot(value) {
    return value === '0' || value === '1';
}

function numberValue(value) {
    let text = '' + value;
    let matched = match(text, /^-?[0-9]+(\.[0-9]+)?$/);
    return matched != null && matched[0] === text ? +text : null;
}

function activeSlot() {
    if (exists('/run/mu300/sim-active-unknown'))
        return '';

    let actual = readFile('/run/mu300-data-sim-actual');
    if (validSlot(actual))
        return actual;

    let card = readFile('/sys/module/sipc_wwan/parameters/card');
    if (validSlot(card))
        return card;

    let configured = cursor().get('unisoc_modem', 'main', 'data_sim');
    return configured === '1' ? '1' : '0';
}

function requestedSlot(value) {
    if (value == null || value === '')
        return activeSlot();
    return '' + value;
}


function readJson(path) {
    let raw = fs.readfile(path);
    if (raw == null)
        return null;
    try {
        return json(raw);
    }
    catch (error) {
        return null;
    }
}

function cacheAge(path) {
    try {
        let state = fs.stat(path);
        if (state == null)
            return -1;
        let stamp = state.mtime;
        if (type(stamp) != 'int' && type(stamp) != 'double')
            return -1;
        return max(0, time() - stamp);
    }
    catch (error) {
        return -1;
    }
}

function modemmanagerStatus(slot, cells) {
    if (!exists('/usr/bin/mmcli') || !exists('/run/t551m-sims.json'))
        return null;
    let directory = '/tmp/unisoc-modem/sim' + slot;
    let cellPath = directory + '/cell.json';
    let sigPath = directory + '/sig.json';
    let cellAge = cacheAge(cellPath);
    let sigAge = cacheAge(sigPath);
    if (cellAge < 0 || sigAge < 0 || cellAge > 15 || sigAge > 15)
        return null;
    let cell = readJson(cellPath);
    let sig = readJson(sigPath);
    if (cell == null || sig == null)
        return null;
    return {
        info: cells ? null : dash.info(slot),
        cell: cell,
        sig: sig,
        cell_age: cellAge,
        sig_age: sigAge,
        refreshing: 0
    };
}

function status(value, cells) {
    let slot = requestedSlot(value);
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };
    let modemmanager = modemmanagerStatus(slot, cells);
    if (modemmanager != null)
        return modemmanager;
    return dash.status(slot, cells);
}

function sysinfo(value) {
    if (value == null || value === '')
        return dash.info(null);
    let slot = '' + value;
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };
    return dash.info(slot);
}

function rates(value) {
    let slot = requestedSlot(value);
    if (!validSlot(slot))
        return { error: 'Invalid SIM slot' };

    let base = slot === '1' ? 8 : 0;
    let device = 'sipa_eth' + base;
    let uptime = split(readFile('/proc/uptime'), ' ');
    let stamp = numberValue(uptime[0]);
    if (stamp == null)
        return { error: 'Clock unavailable' };

    let reply = {
        card: int(slot),
        ts: stamp,
        device: device,
        net: null
    };
    let index = numberValue(readFile(
        '/sys/class/net/' + device + '/ifindex'
    ));
    if (index == null)
        return reply;

    let rx = 0;
    let tx = 0;
    for (let offset = 0; offset < 8; offset++) {
        let path = '/sys/class/net/sipa_eth' + (base + offset);
        if (!exists(path))
            continue;
        let currentRx = numberValue(readFile(
            path + '/statistics/rx_bytes'
        ));
        let currentTx = numberValue(readFile(
            path + '/statistics/tx_bytes'
        ));
        if (currentRx == null || currentTx == null)
            return reply;
        if (currentRx < 0 || currentTx < 0)
            return { error: 'Counters unavailable' };
        rx += currentRx;
        tx += currentTx;
    }

    return {
        card: reply.card,
        ts: reply.ts,
        device: reply.device,
        net: { rx: rx, tx: tx },
        ifindex: index
    };
}

function sharedSmsHead() {
    let state;
    try {
        state = fs.stat('/etc/e5-sms/inbox.json');
    }
    catch (error) {
        state = null;
    }
    if (state == null)
        return null;
    return {
        source: 'e5-sms',
        signature: '' + state.dev.major + ':' + state.dev.minor + ':' +
            state.inode + ':' + state.size + ':' + state.mtime
    };
}

function smsMetadataNumber(value) {
    if (value == null || type(value) == 'object' || type(value) == 'array')
        return null;
    let parsed = numberValue(value);
    if (parsed == null || parsed < 0 || int(parsed) !== parsed)
        return null;
    return parsed;
}

function legacySmsHead() {
    let slots = cursor().get(
        'unisoc_modem', 'main', 'sim_slots'
    ) === '2' ? 2 : 1;
    let signature = '';
    for (let slot = 0; slot < slots; slot++) {
        let index = '' + slot;
        let head = dash.sms_head(index);
        if (head != null && head.error != null)
            return { error: '' + head.error };
        if (
            head == null || type(head) != 'object' || head.adapter ||
            type(head.source) != 'string' || head.source === ''
        )
            return { error: 'SMS metadata unavailable' };
        let count = smsMetadataNumber(head.count);
        let nextId = smsMetadataNumber(head.next_id);
        let mtime = smsMetadataNumber(head.mtime);
        if (count == null || nextId == null || mtime == null)
            return { error: 'SMS metadata unavailable' };
        let part = index + ':' + head.source + ':' + count + ':' +
            nextId + ':' + mtime;
        signature = signature === '' ? part : signature + '|' + part;
    }
    return { source: 'mu300-sms', signature: signature };
}

function smsHead() {
    let shared = sharedSmsHead();
    return shared == null ? legacySmsHead() : shared;
}

return {e5status:{
    status:{args:{slot:''},call:req=>status(req.args.slot,false)},
    cells:{args:{slot:''},call:req=>status(req.args.slot,true)},
    rates:{args:{slot:''},call:req=>rates(req.args.slot)},
    sysinfo:{args:{slot:''},call:req=>sysinfo(req.args.slot || null)},
    sms_head:{call:()=>smsHead()}
}};
