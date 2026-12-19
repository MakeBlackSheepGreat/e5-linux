// NX302J charge policy. The charger driver owns registers, VBUS and OTG.
// Require the match to cover the input: newer ucode may treat ^/$ as line anchors.
function whole(s, re) { let m = match(s, re); return m && m[0] === '' + s ? m : null; }

import * as fs from 'fs';
import * as uci from 'uci';

const ROOT = getenv('MU300_CHARGE_SYS') || '/sys/class/power_supply';
const STATE = getenv('MU300_CHARGE_STATE') || '/run/mu300-charge.json';
const BOARD = getenv('MU300_CHARGE_DEVICE') || trim(fs.readfile('/run/mu300/device') || '');
const cfg = uci.cursor(getenv('MU300_CHARGE_CONFIG') || '/etc/config');
const PKG = 'mu300-charge';
const BAT = ROOT + '/sc27xx-fgu', CHG = ROOT + '/bq256xx-charger';
let saved = false;

function read(path) { return trim(fs.readfile(path) || ''); }
function integer(v, low, high) {
    if (type(v) != 'int' && type(v) != 'string') die('charge_invalid');
    if (!whole('' + v, /^[0-9]{1,3}$/) || int(v) < low || int(v) > high) die('charge_invalid');
    return int(v);
}
function settings() {
    return { enabled: integer(cfg.get(PKG, 'main', 'enabled') || '0', 0, 1),
        start: integer(cfg.get(PKG, 'main', 'start') || '70', 20, 95),
        stop: integer(cfg.get(PKG, 'main', 'stop') || '80', 50, 100),
        power_on: integer(cfg.get(PKG, 'main', 'power_on') ?? '0', 0, 1),
        paused: integer(cfg.get(PKG, 'main', 'paused') || '0', 0, 1),
        full_once: integer(cfg.get(PKG, 'main', 'full_once') || '0', 0, 1) };
}
function store(values) {
    for (let key, value in values)
        if (!cfg.set(PKG, 'main', key, '' + value)) die('charge_save_failed');
    if (!cfg.commit(PKG)) die('charge_save_failed');
    saved = true;
}
function previous() {
    try { return json(fs.readfile(STATE)) || {}; } catch (e) { return {}; }
}
function supported() { return BOARD == 'nx302j'; }
function available() {
    return supported() && read(BAT + '/present') == '1' &&
        !!whole(read(BAT + '/capacity'), /^(100|[0-9]{1,2})$/) &&
        !!(fs.stat(CHG + '/charge_type')?.mode & 128);
}
function snapshot(c) {
    let old = previous(), valid = available();
    let cap = valid ? int(read(BAT + '/capacity')) : null;
    let current = valid ? read(BAT + '/current_now') : '';
    return { ok: true, supported: supported(), available: valid, capacity: cap,
        current_ma: whole(current, /^-?[0-9]+$/) ? int(current) / 1000 : null,
        status: valid ? read(CHG + '/status') : '', online: valid && read(CHG + '/online') == '1',
        enabled: !!c.enabled, start: c.start, stop: c.stop, power_on: !!c.power_on, full_once: !!c.full_once,
        paused: !!c.paused, stopped: !!old.stopped, reason: old.reason || '', pending: !!old.pending };
}
function remember(state) {
    const temp = STATE + '.new';
    let text = sprintf('%J\n', state);
    if (fs.writefile(temp, text) != length(text) || !fs.rename(temp, STATE)) {
        fs.unlink(temp); die('charge_state_failed');
    }
}
function apply(c) {
    if (!available()) die('charge_unavailable');
    let s = snapshot(c), old = previous();
    
    let now=int(read('/proc/uptime'));
    let at_max=c.full_once && !c.paused && s.online && s.capacity==100;
    let since=null;
    if (at_max && s.status=='Charging' && !match(read(CHG+'/usb_type'),/\[ACA\]/)) {
        since=type(old.since)=='int' && type(old.last)=='int' && old.since<=old.last &&
              now>=old.last && now-old.last<=65 ? old.since : now;
    }
    if (at_max && (s.status=='Full' || (since!=null && now-since>=120))) {
        since=null;
        store({full_once: 0}); c.full_once = 0;
    }
    let reason = c.paused ? 'manual' : '';
    if (!reason && c.enabled && !c.full_once &&
        (s.capacity >= c.stop || (s.capacity > c.start && old.reason == 'limit' && old.stopped))) reason = 'limit';
    let stopped = length(reason) > 0;
    let owned = !!(c.enabled || c.paused || c.full_once);
    // Never enable battery charging while the port is sourcing OTG power.
    // Leave the previous pause owned until the next sink/charger event.
    let source = !!match(read(CHG + '/usb_type'), /\[ACA\]/);
    const TYPEC = getenv('MU300_CHARGE_TYPEC') || '/sys/class/typec';
    for (let path in fs.glob(TYPEC + '/port*/power_role') || [])
        if (match(read(path), /\[source\]/) || read(path) == 'source') source = true;
    if (!stopped && source && old.stopped) {
        remember({owned: true, stopped: true, reason: old.reason, pending: true});
        return snapshot(c);
    }
    // Default-disabled policy does not take ownership of the charger.
    if (stopped || owned || old.owned) {
        if ((stopped && read(CHG + '/charge_type') != 'N/A') || old.stopped !== stopped || !old.owned || old.pending) {
            let text = stopped ? 'N/A' : 'Fast';
            if (!stopped && source) {
                remember({owned, stopped: false, reason: '', pending: false});
                return snapshot(c);
            }
            if (fs.writefile(CHG + '/charge_type', text) != length(text) || read(CHG + '/charge_type') != text) die('charge_apply_failed');
        }
    }
    remember({owned, stopped, reason, pending:false, since, last:now});
    return snapshot(c);
}

// Appended to the board-checked mu300 charge policy at build time.
// bq256xx reports the hardware charge phase, not the last command written.
// Enabling may therefore read back as Trickle (or N/A with no VBUS).
function applyCharge(c) {
    if (!available()) die('charge_unavailable');
    let s = snapshot(c), old = previous();
    let now = int(read('/proc/uptime'));
    // Never count or complete a charge while the port is sourcing OTG power.
    let source = !!match(read(CHG + '/usb_type'), /\[ACA\]/);
    const TYPEC = getenv('MU300_CHARGE_TYPEC') || '/sys/class/typec';
    let roles = fs.glob(TYPEC + '/port*/power_role') || [];
    for (let path in roles)
        if (match(read(path), /\[source\]/) || read(path) == 'source') source = true;
    let at_max = c.full_once && !c.paused && !source && s.online && s.capacity == 100;
    let since = null;
    if (at_max && s.status == 'Charging') {
        since = type(old.since) == 'int' && type(old.last) == 'int' && old.since <= old.last &&
            now >= old.last && now - old.last <= 65 ? old.since : now;
    }
    if (at_max && (s.status == 'Full' || (since != null && now - since >= 120))) {
        since = null;
        store({full_once: 0});
        c.full_once = 0;
    }
    let reason = c.paused ? 'manual' : '';
    if (!reason && c.enabled && !c.full_once &&
        (s.capacity >= c.stop || (s.capacity > c.start && old.reason == 'limit' && old.stopped))) reason = 'limit';
    let stopped = length(reason) > 0;
    let owned = !!(c.enabled || c.paused || c.full_once);
    // Hold any new charging request until a sink returns, even without a
    // previous stop. Dropping pending here would make the next tick a no-op.
    if (!stopped && source && (owned || old.stopped)) {
        remember({owned: true, stopped: true, reason: old.reason || '', pending: true});
        return snapshot(c);
    }
    // Default-disabled policy does not take ownership of the charger.
    if (stopped || owned || old.owned) {
        if ((stopped && read(CHG + '/charge_type') != 'N/A') || old.stopped !== stopped ||
            !old.owned || old.pending) {
            let text = stopped ? 'N/A' : 'Fast';
            if (!stopped && source) {
                remember({owned, stopped: false, reason: '', pending: false});
                return snapshot(c);
            }
            if (fs.writefile(CHG + '/charge_type', text) != length(text)) die('charge_apply_failed');
            // Keep the stop requirement strict; enabling has no Fast phase guarantee.
            if (stopped && read(CHG + '/charge_type') != 'N/A') die('charge_apply_failed');
        }
    }
    remember({owned, stopped, reason, pending: false, since, last: now});
    return snapshot(c);
}

try {
    let action = ARGV[0], c = settings();
    if (c.start >= c.stop) die('charge_threshold_order');
    if (action != 'get' && !available()) die('charge_unavailable');
    if (action=='set' && ARGV[1]=='power_on') {
        let v=integer(ARGV[2],0,1);
        if (!fs.access('/etc/rc.d/S08nx-charge-mode','x')) die('charge_unavailable');
        store({power_on:v,nx_gate:1});
        let check=uci.cursor(getenv('MU300_CHARGE_CONFIG') || '/etc/config');
        if (check.get(PKG,'main','power_on')!==''+v || check.get(PKG,'main','nx_gate')!=='1') die('charge_readback_failed');
        c.power_on=v;
        action='get';
    }
    if (action == 'configure') {
        // Validate both bounds before committing either. The caller holds
        // the same lock as the screen and the periodic charge worker.
        if (length(ARGV) < 4 || length(ARGV) > 5) die('charge_invalid');
        let values = { enabled: integer(ARGV[1],0,1), start: integer(ARGV[2],20,95),
            stop: integer(ARGV[3],50,100) };
        if (values.start >= values.stop) die('charge_threshold_order');
        let power_on = null;
        if (length(ARGV) == 5) {
            power_on = integer(ARGV[4],0,1);
            if (power_on != c.power_on && !fs.access('/etc/rc.d/S08nx-charge-mode','x'))
                die('charge_unavailable');
        }
        // Old Web clients resend the current value. Only an explicit change
        // claims the NX boot gate, matching set power_on.
        let write_power_on = power_on != null && power_on != c.power_on;
        if (write_power_on) {
            values.power_on = power_on;
            values.nx_gate = 1;
        }
        if (!values.enabled) values.full_once=0;
        if (c.start != values.start || c.stop != values.stop || c.enabled != values.enabled ||
            (!values.enabled && c.full_once) || write_power_on) {
            store(values);
            let check=uci.cursor(getenv('MU300_CHARGE_CONFIG') || '/etc/config');
            for (let k, v in values) {
                if (check.get(PKG,'main',k) !== ''+v) die('charge_readback_failed');
                c[k]=v;
            }
        }
        action='apply';
    }
    if (action == 'set') {
        let id = ARGV[1], v;
        if (id == 'start') v=integer(ARGV[2],20,95);
        else if (id == 'stop') v=integer(ARGV[2],50,100);
        else if (id in ['enabled','paused','full_once']) v=integer(ARGV[2],id=='full_once'?1:0,1);
        else die('charge_invalid');
        if (c[id] != v) {
            c[id]=v;
            if (c.start >= c.stop) die('charge_threshold_order');
            // Changing thresholds does not clear an explicit manual pause.
            if (id == 'paused' || (id == 'enabled' && !v)) c.full_once=0;
            if (id == 'full_once') c.paused=0;
            store(c);
        }
    } else if (!(action in ['get','apply'])) die('charge_invalid');
    let state=action=='get' ? snapshot(c) : applyCharge(c);
    state.nx_gate=cfg.get(PKG,'main','nx_gate')=='1';
    state.charge_type=read(CHG+'/charge_type');
    if (action!='get' && state.stopped && !state.pending && state.charge_type!='N/A')
        die('charge_readback_failed');
    print(sprintf('%J\n',state));
} catch (e) {
    let error=match(''+(e?.message||e),/charge_[a-z_]+/)?.[0] || 'charge_unavailable';
    print(sprintf('%J\n',{ok:false,error,saved}));
}
