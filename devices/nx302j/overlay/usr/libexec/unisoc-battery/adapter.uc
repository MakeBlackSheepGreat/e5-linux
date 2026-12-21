import * as fs from 'fs';
import { snapshot, text } from './read.uc';

export function profile(root) {
    root = root ?? '';
    const board = text(root + '/etc/e5/device-profile');
    if (board != 'nx302j') return null;
    const raw = fs.readfile(root + '/sys/firmware/devicetree/base/charger-manager/cm-shutdown-voltage');
    let voltage = null;
    if (raw != null && length(raw) == 4)
        voltage = ord(raw, 0) * 16777216 + ord(raw, 1) * 65536 + ord(raw, 2) * 256 + ord(raw, 3);
    if (!(voltage > 0)) die('battery-guard: NX302J shutdown voltage is missing\n');
    // Match the stock FGU shutdown gate, using the board's own design minimum
    // when present. Five consecutive samples keep the guard debounced.
    const alarm = fs.readfile(root + '/sys/firmware/devicetree/base/battery/voltage-min-design-microvolt');
    let alarm_uv = 3400000;
    if (alarm != null && length(alarm) == 4) {
        const value = ord(alarm, 0) * 16777216 + ord(alarm, 1) * 65536 + ord(alarm, 2) * 256 + ord(alarm, 3);
        if (value > alarm_uv) alarm_uv = value;
    }
    return { uvlo: { shutdown_uv: voltage, offset_uv: 120000,
                     check_below_uv: alarm_uv, interval_ms: 800, samples: 5 } };
};

export function sample(root) {
    root = root ?? '/sys/class/power_supply';
    return snapshot(root, ['sc27xx-fgu', 'battery']);
};
