// NX302J_HOTSPOT_COMPAT_V1
// DEPRECATED legacy standalone-hostapd compatibility template.
// The active NX302J hotspot backend is hotspot-standard-uci.uc, staged as
// /usr/libexec/unisoc-modem/hotspot.uc. This file stays only so old roots and
// migration tests can recognize the retired standalone owner. It performs no
// UCI, ubus, hostapd or service operation.
const DEPRECATED = 'DEPRECATED: use the standard UCI/netifd hotspot backend';

function unavailable() {
    return {
        available: false,
        configured: false,
        enabled: false,
        up: false,
        iface: 'default_radio0',
        radio: 'radio0',
        device: 'wlan0',
        section: 'default_radio0',
        ifname: 'wlan0',
        owner: 'hostapd.wlan0',
        manager: 'netifd',
        ssid: null,
        secured: false,
        hidden: false,
        encryption: 'none',
        channel: null,
        band: null,
        freq: null,
        qr_revision: null,
        error: DEPRECATED,
        clients_known: false,
        clients: []
    };
}

export function snapshot(c) {
    return unavailable();
};

export function config(c) {
    return { available: false, enabled: false };
};

export function runtime(c) {
    return null;
};

export function status(c, runtime_value, selected, device) {
    return { available: false, up: false, error: DEPRECATED };
};

export function set(c, on, runtime_value, selected, device, reload) {
    return { ok: false, error: DEPRECATED };
};

export function update(c, changes) {
    return { ok: false, error: DEPRECATED };
};

export function ufi_fields(c) {
    return { WiFiModuleSwitch: '0', ResponseList: [] };
};

export function ufi_action(c, form) {
    return { ok: false, error: DEPRECATED };
};
