// NX302J native e5-charge controller.
// One policy implementation shared by /usr/libexec/e5-charge and the
// e5-charge RPC/UI adapters. The charger driver owns registers, VBUS and OTG.
// Require the match to cover the input: newer ucode may treat ^/$ as line anchors.
function whole(s, re) { let m = match(s, re); return m && m[0] === '' + s ? m : null; }

import * as fs from 'fs';
import * as uci from 'uci';

export function controller(root, config) {
    root ??= '';
    config ??= '/etc/config';

    const PKG = 'e5-charge';
    const SYS = getenv('E5_CHARGE_SYS') ||
        (root ? root + '/sys/class/power_supply' : '/sys/class/power_supply');
    const STATE = getenv('E5_CHARGE_STATE') ||
        (root ? root + '/run/e5-charge.json' : '/run/e5-charge.json');
    const BOARD = getenv('E5_CHARGE_DEVICE') ||
        trim(fs.readfile(root + '/etc/e5/device-profile') || '');
    const TYPEC = getenv('E5_CHARGE_TYPEC') ||
        (root ? root + '/sys/class/typec' : '/sys/class/typec');
    const BAT = SYS + '/sc27xx-fgu';
    const CHG = SYS + '/bq256xx-charger';
    const DISCHARGE_IINDPM = 100000;
    const DEFAULT_IINDPM = 500000;
    // NX302J stock battery node dcp-jeita-temp-table, in 0.1 C with the
    // DTB's 1000 offset removed. current_ua 0 stops charging, voltage_uv is the
    // terminal voltage for that zone. The BQ256xx node has its own NTC
    // hardware protection; this mirrors the stock charger-manager JEITA
    // current/voltage ladder for the mainline charger.
    const JEITA = [
        { temp: 0, recovery: 30, current: 0, voltage: 4400000 },
        { temp: 50, recovery: 80, current: 1400000, voltage: 4400000 },
        { temp: 100, recovery: 130, current: 1400000, voltage: 4400000 },
        { temp: 450, recovery: 420, current: 3000000, voltage: 4400000 },
        { temp: 550, recovery: 520, current: 2400000, voltage: 4100000 },
    ];
    const DEFAULT_CHARGE_CURRENT = 3000000;
    const DEFAULT_CHARGE_VOLTAGE = 4400000;
    let saved = false;

    function read(path) { return trim(fs.readfile(path) || ''); }

    function integer(v, low, high) {
        if (type(v) != 'int' && type(v) != 'string') die('charge_invalid');
        if (!whole('' + v, /^[0-9]{1,3}$/) || int(v) < low || int(v) > high)
            die('charge_invalid');
        return int(v);
    }

    function settings() {
        const cfg = uci.cursor(config);
        return {
            enabled: integer(cfg.get(PKG, 'main', 'enabled') || '0', 0, 1),
            start: integer(cfg.get(PKG, 'main', 'start') || '70', 20, 95),
            stop: integer(cfg.get(PKG, 'main', 'stop') || '80', 50, 100),
            power_on: integer(cfg.get(PKG, 'main', 'power_on') ?? '0', 0, 1),
            paused: integer(cfg.get(PKG, 'main', 'paused') || '0', 0, 1),
            full_once: integer(cfg.get(PKG, 'main', 'full_once') || '0', 0, 1)
        };
    }

    function store(values) {
        const cfg = uci.cursor(config);
        for (let key, value in values)
            if (!cfg.set(PKG, 'main', key, '' + value)) die('charge_save_failed');
        if (!cfg.commit(PKG)) die('charge_save_failed');
        saved = true;
    }

    function previous() {
        try {
            let value = json(fs.readfile(STATE) || '{}');
            return type(value) == 'object' && value != null ? value : {};
        } catch (e) {
            return {};
        }
    }

    function supported() { return BOARD == 'nx302j'; }

    function capacity() {
        let raw = read(BAT + '/capacity');
        let value = whole(raw, /^[0-9]{1,3}$/) ? int(raw) : null;
        if (value == null || value > 110) return null;
        return value >= 100 ? 100 : value;
    }

    function available() {
        return supported() && read(BAT + '/present') == '1' &&
            capacity() != null &&
            !!(fs.stat(CHG + '/charge_type')?.mode & 128);
    }

    function snapshot(c) {
        const cfg = uci.cursor(config);
        let old = previous(), valid = available();
        let cap = valid ? capacity() : null;
        let current = valid ? read(BAT + '/current_now') : '';
        return {
            ok: true,
            supported: supported(),
            available: valid,
            capacity: cap,
            current_ma: whole(current, /^-?[0-9]+$/) ? int(current) / 1000 : null,
            status: valid ? read(CHG + '/status') : '',
            online: valid && read(CHG + '/online') == '1',
            enabled: !!c.enabled,
            start: c.start,
            stop: c.stop,
            power_on: !!c.power_on,
            full_once: !!c.full_once,
            paused: !!c.paused,
            stopped: !!old.stopped,
            reason: old.reason || '',
            pending: !!old.pending,
            nx_gate: cfg.get(PKG, 'main', 'nx_gate') == '1',
            charge_type: valid ? read(CHG + '/charge_type') : ''
        };
    }

    function remember(state) {
        let temp = STATE + '.new';
        let text = sprintf('%J\n', state);
        let parent = replace(STATE, /\/[^/]+$/, '');
        if (parent && parent != STATE) fs.mkdir(parent);
        if (fs.writefile(temp, text) != length(text) || !fs.rename(temp, STATE)) {
            fs.unlink(temp);
            die('charge_state_failed');
        }
    }

    function otg_source() {
        let source = !!match(read(CHG + '/usb_type'), /\[ACA\]/);
        for (let path in fs.glob(TYPEC + '/port*/power_role') || [])
            if (match(read(path), /\[source\]/) || read(path) == 'source') source = true;
        return source;
    }

    function input_limit_number(value) {
        if (type(value) == 'int')
            return value >= 100000 && value <= 3200000 ? value : null;
        let text = trim(value == null ? '' : '' + value);
        if (!whole(text, /^[0-9]{6,7}$/))
            return null;
        let number = int(text);
        return number >= 100000 && number <= 3200000 ? number : null;
    }

    function saved_restore_limit(old) {
        let value = input_limit_number(old?.iindpm_restore);
        return value != null && value > DISCHARGE_IINDPM ? value : null;
    }

    function write_input_limit(value) {
        let path = CHG + '/input_current_limit';
        let text = '' + value + '\n';
        if (fs.writefile(path, text) != length(text))
            die('charge_apply_failed');
        if (input_limit_number(read(path)) != value)
            die('charge_apply_failed');
    }

    function charge_number(value, low, high) {
        if (type(value) == 'int')
            return value >= low && value <= high ? value : null;
        let text = trim(value == null ? '' : '' + value);
        if (!whole(text, /^[0-9]{1,8}$/))
            return null;
        let number = int(text);
        return number >= low && number <= high ? number : null;
    }

    function write_charge_prop(name, value, low, high) {
        let path = CHG + '/' + name;
        let text = '' + value + '\n';
        if (fs.writefile(path, text) != length(text))
            die('charge_apply_failed');
        if (charge_number(read(path), low, high) != value)
            die('charge_apply_failed');
    }

    function battery_temp() {
        let value = charge_number(read(BAT + '/temp'), -400, 1000);
        return value == null ? null : value;
    }

    // Match upstream charger-manager: any concrete charger health fault
    // stops charging until the charger reports Good again. Unknown is the
    // bootstrap state and must not block a healthy charger.
    function charger_health_fault() {
        let health = read(CHG + '/health');
        return health != '' && health != 'Unknown' && health != 'Good';
    }

    // Match cm_check_battery_voltage: an FGU overvoltage latch clears once
    // the measured battery voltage is back below the programmed CV limit.
    function battery_overvoltage() {
        if (read(BAT + '/health') != 'Overvoltage')
            return false;
        let voltage = charge_number(read(BAT + '/voltage_now'), 0, 10000000);
        let limit = charge_number(
            read(CHG + '/constant_charge_voltage'), 3000000, 5000000);
        return voltage == null || limit == null || voltage > limit;
    }

    // Match the stock charger-manager selection: walk the ascending table
    // from hot to cold, return i + 1, and treat 0 / table length as a stop.
    // Keep the stock recovery-temperature hysteresis so a hot or cold stop
    // does not immediately re-enter a normal charging zone on the first
    // degree of movement. The next row supplies current and voltage.
    function jeita_temp_status(temp, key) {
        for (let i = length(JEITA) - 1; i >= 0; i--)
            if ((i > 0 && temp >= JEITA[i][key]) ||
                (i == 0 && temp > JEITA[0][key]))
                return i + 1;
        return 0;
    }

    function jeita_zone(old, temp) {
        let previous = (type(old?.jeita_zone) == 'int' || type(old?.jeita_zone) == 'string')
            ? int(old.jeita_zone) : null;
        if (temp == null)
            return 3;
        let status = jeita_temp_status(temp, 'temp');
        if (status == 0 || status == length(JEITA))
            return status;
        let recovery = jeita_temp_status(temp, 'recovery');
        let previous_temp = (type(old?.jeita_temp) == 'int' || type(old?.jeita_temp) == 'string')
            ? int(old.jeita_temp) : null;
        if (previous == null || previous < 0 || previous > length(JEITA) ||
            previous_temp == null)
            return status;
        let target = previous;
        if (previous_temp > temp) {
            if (recovery == length(JEITA)) {
                if (target >= recovery) target = recovery;
            } else if (JEITA[recovery].temp > JEITA[recovery].recovery) {
                if (target >= recovery) target = recovery;
            } else if (target >= status) {
                target = status;
            }
        } else {
            if (recovery == length(JEITA)) {
                if (target <= status) target = status;
            } else if (JEITA[recovery].temp < JEITA[recovery].recovery) {
                if (target <= recovery) target = recovery;
            } else if (target <= status) {
                target = status;
            }
        }
        return target;
    }

    function jeita_row(zone) {
        if (zone <= 0 || zone >= length(JEITA))
            return null;
        return JEITA[zone];
    }

    function sync_jeita(old, stopped, source, temp) {
        let zone = jeita_zone(old, temp);
        let active = !stopped && !source;
        let row = jeita_row(zone);
        let current = DEFAULT_CHARGE_CURRENT;
        if (active) {
            current = row ? row.current : 0;
            if (current > DEFAULT_CHARGE_CURRENT)
                current = DEFAULT_CHARGE_CURRENT;
        }
        let voltage = active ? (row ? row.voltage : DEFAULT_CHARGE_VOLTAGE) : DEFAULT_CHARGE_VOLTAGE;
        if (fs.stat(CHG + '/constant_charge_current') == null ||
            fs.stat(CHG + '/constant_charge_voltage') == null)
            return zone;
        if (charge_number(read(CHG + '/constant_charge_current'), 0, 5000000) != current)
            write_charge_prop('constant_charge_current', current, 0, 5000000);
        if (charge_number(read(CHG + '/constant_charge_voltage'), 3000000, 5000000) != voltage)
            write_charge_prop('constant_charge_voltage', voltage, 3000000, 5000000);
        return zone;
    }

    // BQ256xx keeps VBUS feeding VSYS after stop. Limit input current while
    // stopped so the battery supplies the system load and drops toward start,
    // matching upstream's HiZ discharge behavior on no-power-path chargers.
    function sync_input_limit(old, stopped, source) {
        let path = CHG + '/input_current_limit';
        if (!(fs.stat(path)?.mode & 128))
            return null;
        let current = input_limit_number(read(path));
        let saved = saved_restore_limit(old);
        if (stopped && !source) {
            let restore = current != null && current > DISCHARGE_IINDPM
                ? current : (saved != null ? saved : DEFAULT_IINDPM);
            if (current != DISCHARGE_IINDPM)
                write_input_limit(DISCHARGE_IINDPM);
            return restore;
        }
        if (current == null || current <= DISCHARGE_IINDPM) {
            let restore = saved != null ? saved : DEFAULT_IINDPM;
            if (restore != null)
                write_input_limit(restore);
        }
        return null;
    }

    // The BQ256xx reports the hardware charge phase, not the last command.
    // Enabling may read back as Trickle (or N/A without VBUS).
    function applyCharge(c) {
        if (!available()) die('charge_unavailable');
        let s = snapshot(c), old = previous();
        let now = int(read('/proc/uptime'));
        // Never count or complete a charge while the port is sourcing OTG.
        let source = otg_source();
        let temp = battery_temp();
        let jeita = sync_jeita(old, false, false, temp);
        let health_fault = charger_health_fault() || battery_overvoltage();
        let at_max = c.full_once && !c.paused && !source &&
            s.online && s.capacity == 100;
        let since = null;
        if (at_max && s.status == 'Charging') {
            since = type(old.since) == 'int' && type(old.last) == 'int' &&
                old.since <= old.last && now >= old.last && now - old.last <= 65
                ? old.since : now;
        }
        if (at_max && (s.status == 'Full' || (since != null && now - since >= 120))) {
            since = null;
            store({full_once: 0});
            c.full_once = 0;
        }
        let reason = c.paused ? 'manual' : '';
        if (!reason && health_fault && !source)
            reason = 'health';
        if (!reason && c.enabled && !c.full_once &&
            (s.capacity >= c.stop ||
             (s.capacity > c.start && old.reason == 'limit' && old.stopped)))
            reason = 'limit';
        let stopped = length(reason) > 0;
        let owned = !!(c.enabled || c.paused || c.full_once);
        // Hold a new charging request until a sink returns, even without a
        // previous stop. Dropping pending would make the next tick a no-op.
        if (!stopped && source && (owned || old.stopped)) {
            sync_input_limit(old, false, source);
            jeita = sync_jeita(old, true, source, temp);
            remember({owned: true, stopped: true, reason: old.reason || '',
                pending: true, iindpm_restore: null, jeita_zone: jeita,
                jeita_temp: temp});
            return snapshot(c);
        }
        // Default-disabled policy does not take ownership of the charger.
        if (stopped || owned || old.owned || old.stopped) {
            if ((stopped && read(CHG + '/charge_type') != 'N/A') ||
                old.stopped !== stopped || !old.owned || old.pending) {
                let text = stopped ? 'N/A' : 'Fast';
                if (!stopped && source) {
                    jeita = sync_jeita(old, true, source, temp);
                    remember({owned, stopped: false, reason: '', pending: false,
                        iindpm_restore: null, jeita_zone: jeita,
                        jeita_temp: temp});
                    return snapshot(c);
                }
                if (fs.writefile(CHG + '/charge_type', text) != length(text))
                    die('charge_apply_failed');
                // Keep the stop requirement strict; enabling has no Fast phase guarantee.
                if (stopped && read(CHG + '/charge_type') != 'N/A')
                    die('charge_apply_failed');
            }
        }
        let iindpm_restore = sync_input_limit(old, stopped, source);
        jeita = sync_jeita(old, stopped, source, temp);
        remember({owned, stopped, reason, pending: false, since, last: now,
            iindpm_restore: stopped ? iindpm_restore : null,
            jeita_zone: jeita, jeita_temp: temp});
        return snapshot(c);
    }

    function apply() {
        let c = settings();
        if (c.start >= c.stop) die('charge_threshold_order');
        let state = applyCharge(c);
        if (state.stopped && !state.pending && state.charge_type != 'N/A')
            die('charge_readback_failed');
        return state;
    }

    function tick() {
        let c = settings();
        if (!available()) return snapshot(c);
        return apply();
    }

    function get() {
        let c = settings();
        if (c.start >= c.stop) die('charge_threshold_order');
        return snapshot(c);
    }

    function configure(argv) {
        let c = settings();
        if (c.start >= c.stop) die('charge_threshold_order');
        if (length(argv) < 4 || length(argv) > 5) die('charge_invalid');
        let values = {
            enabled: integer(argv[1], 0, 1),
            start: integer(argv[2], 20, 95),
            stop: integer(argv[3], 50, 100)
        };
        if (values.start >= values.stop) die('charge_threshold_order');
        let power_on = null;
        if (length(argv) == 5) {
            power_on = integer(argv[4], 0, 1);
            if (power_on != c.power_on &&
                !fs.access('/etc/rc.d/S08nx-charge-mode', 'x'))
                die('charge_unavailable');
        }
        // Old Web clients resend the current value. Only an explicit change
        // claims the NX boot gate, matching set power_on.
        let write_power_on = power_on != null && power_on != c.power_on;
        if (write_power_on) {
            values.power_on = power_on;
            values.nx_gate = 1;
        }
        if (!values.enabled) values.full_once = 0;
        if (c.start != values.start || c.stop != values.stop ||
            c.enabled != values.enabled || (!values.enabled && c.full_once) ||
            write_power_on) {
            store(values);
            let check = uci.cursor(config);
            for (let k, v in values)
                if (check.get(PKG, 'main', k) !== '' + v)
                    die('charge_readback_failed');
        }
        return apply();
    }

    function setValue(id, raw) {
        let c = settings();
        if (c.start >= c.stop) die('charge_threshold_order');
        if (id == 'power_on') {
            let v = integer(raw, 0, 1);
            if (!fs.access('/etc/rc.d/S08nx-charge-mode', 'x'))
                die('charge_unavailable');
            store({power_on: v, nx_gate: 1});
            let check = uci.cursor(config);
            if (check.get(PKG, 'main', 'power_on') !== '' + v ||
                check.get(PKG, 'main', 'nx_gate') !== '1')
                die('charge_readback_failed');
            return get();
        }
        let v;
        if (id == 'start') v = integer(raw, 20, 95);
        else if (id == 'stop') v = integer(raw, 50, 100);
        else if (id in ['enabled', 'paused', 'full_once'])
            v = integer(raw, id == 'full_once' ? 1 : 0, 1);
        else die('charge_invalid');
        if (c[id] != v) {
            c[id] = v;
            if (c.start >= c.stop) die('charge_threshold_order');
            // Changing thresholds does not clear an explicit manual pause.
            if (id == 'paused' || (id == 'enabled' && !v)) c.full_once = 0;
            if (id == 'full_once') c.paused = 0;
            store(c);
        }
        return apply();
    }

    function status() {
        let s = settings(), old = previous();
        return sprintf('capacity=%s status=%s stopped=%s enabled=%d stop=%d start=%d full_once=%d\n',
            capacity() ?? '', read(CHG + '/status'),
            old.stopped ? '1' : '0', s.enabled ? 1 : 0,
            s.stop, s.start, s.full_once ? 1 : 0);
    }

    function init() {
        let parent = replace(STATE, /\/[^/]+$/, '');
        if (parent && parent != STATE) fs.mkdir(parent);
    }

    function stop() {
        let old = previous();
        let source = otg_source();
        sync_input_limit(old, false, source);
        sync_jeita(old, false, source, battery_temp());
        if (!available()) return;
        if (!source && read(CHG + '/charge_type') != 'Fast') {
            let text = 'Fast';
            if (fs.writefile(CHG + '/charge_type', text) != length(text))
                die('charge_apply_failed');
        }
        if (source)
            remember({owned: true, stopped: true, reason: old.reason || '',
                pending: true, iindpm_restore: null});
        else
            remember({owned: false, stopped: false, reason: '', pending: false,
                iindpm_restore: null});
    }

    return {
        settings, snapshot, get, apply, configure, setValue,
        pause: () => setValue('paused', '1'),
        resume: () => setValue('paused', '0'),
        fullOnce: () => setValue('full_once', '1'),
        tick, status, init, stop,
        saved: () => saved
    };
};
