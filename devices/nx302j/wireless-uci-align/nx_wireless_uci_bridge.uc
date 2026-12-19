// NX302J_WIRELESS_UCI_COMPAT_BRIDGE_V1
// Read-only bridge from the independent hostapd.wlan0 owner to the field
// vocabulary used by upstream NX302J / changxing60 wireless status consumers.
//
// This module never imports uci, never writes files, never calls system(),
// never registers or replaces the ubus network.wireless object, never invokes
// wifi reload/config, and never loads or unloads WLAN modules.

'use strict';

const fs = require('fs');
const ubus = require('ubus');

const HOSTAPD_OBJECT = 'hostapd.wlan0';
const HOSTAPD_CONF = '/run/mu300-hostapd.conf';
const BRIDGE_LINK = '/sys/class/net/br-lan/brif/wlan0';
const RADIO_ALIAS = 'radio0';
const IFACE_ALIAS = 'default_radio0';
const IFNAME = 'wlan0';

const SAFE_CONFIG = {
    interface: true,
    driver: true,
    ssid: true,
    country_code: true,
    bridge: true,
    hw_mode: true,
    channel: true,
    ieee80211n: true,
    ieee80211ac: true,
    ht_capab: true,
    vht_oper_chwidth: true,
    vht_oper_centr_freq_seg0_idx: true,
    wmm_enabled: true,
    auth_algs: true,
    wpa: true,
    wpa_key_mgmt: true,
    wpa_pairwise: true,
    rsn_pairwise: true,
    ignore_broadcast_ssid: true
};

function whole(value, expression) {
    let matched = match('' + value, expression);
    return matched && matched[0] === '' + value ? matched : null;
}

function integer(value) {
    if (type(value) == 'int')
        return value;
    if (type(value) == 'double' && value == int(value))
        return int(value);
    if (type(value) == 'string' && whole(trim(value), /^[0-9]+$/))
        return int(trim(value), 10);
    return null;
}

function path_exists(path) {
    try { return fs.stat(path) != null; } catch (e) { return false; }
}

function read_config() {
    let raw = null;
    try { raw = fs.readfile(HOSTAPD_CONF); } catch (e) { raw = null; }
    let safe = {};
    if (type(raw) != 'string')
        return safe;
    let lines = split(raw, '\n');
    for (let i = 0; i < length(lines); i++) {
        let line = trim(lines[i]);
        if (!line || substr(line, 0, 1) == '#')
            continue;
        let at = index(line, '=');
        if (at <= 0)
            continue;
        let name = trim(substr(line, 0, at));
        if (SAFE_CONFIG[name] === true)
            safe[name] = trim(substr(line, at + 1));
    }
    return safe;
}

function hostapd_status() {
    try {
        let bus = ubus.connect();
        if (!bus)
            return null;
        let reply = bus.call(HOSTAPD_OBJECT, 'get_status', {});
        return type(reply) == 'object' ? reply : null;
    } catch (e) {
        return null;
    }
}

function band_of(freq, hw_mode) {
    if (freq != null) {
        if (freq >= 5000)
            return '5g';
        if (freq >= 2400 && freq < 2500)
            return '2g';
    }
    if (hw_mode == 'a')
        return '5g';
    if (hw_mode == 'b' || hw_mode == 'g')
        return '2g';
    return null;
}

function htmode_of(cfg) {
    if (cfg.ieee80211ac == '1' && cfg.vht_oper_chwidth == '1')
        return 'VHT80';
    if (cfg.ieee80211n == '1') {
        if (cfg.ht_capab != null && index(cfg.ht_capab, 'HT40') >= 0)
            return 'HT40';
        return 'HT20';
    }
    return null;
}

function encryption_of(cfg) {
    let wpa = cfg.wpa ?? '';
    let km = cfg.wpa_key_mgmt ?? '';
    let pairwise = cfg.rsn_pairwise ?? '';
    if (wpa == '2' && index(km, 'WPA-PSK') >= 0 && index(pairwise, 'CCMP') >= 0)
        return 'psk2+ccmp';
    if ((wpa == '' || wpa == '0') && index(cfg.auth_algs ?? '', '1') >= 0 && !length(km))
        return 'none';
    return null;
}

export function projection() {
    let status = hostapd_status();
    let cfg = read_config();
    let conflicts = [];
    if (!status) {
        return {
            schema: 'nx302j-wireless-uci-compat-bridge/v1',
            synthetic: true,
            live_uci: false,
            owner: HOSTAPD_OBJECT,
            available: false,
            projectable: false,
            enabled: false,
            error: 'hostapd.wlan0 status unavailable',
            conflicts: conflicts,
            cannot_masquerade: [
                'Compatibility map only; ubus network.wireless is not replaced.'
            ]
        };
    }

    let enabled = status.status == 'ENABLED';
    let status_ssid = type(status.ssid) == 'string' && length(status.ssid) ? status.ssid : null;
    let cfg_ssid = type(cfg.ssid) == 'string' && length(cfg.ssid) ? cfg.ssid : null;
    if (status_ssid != null && cfg_ssid != null && status_ssid != cfg_ssid)
        push(conflicts, 'ssid');
    let ssid = status_ssid ?? cfg_ssid;

    let status_channel = integer(status.channel);
    let cfg_channel = integer(cfg.channel);
    if (status_channel != null && cfg_channel != null && status_channel != cfg_channel)
        push(conflicts, 'channel');
    let channel = status_channel ?? cfg_channel;

    let freq = type(status.freq) == 'int' || type(status.freq) == 'double' ?
        int(status.freq) : null;
    let band = band_of(freq, cfg.hw_mode);
    let htmode = htmode_of(cfg);
    let country = type(cfg.country_code) == 'string' ?
        uc(trim(cfg.country_code)) : null;
    if (country != null && !whole(country, /^[A-Z]{2}$/))
        country = null;
    let encryption = encryption_of(cfg);
    let driver = type(status.driver) == 'string' ? status.driver : (cfg.driver ?? null);
    if (type(status.driver) == 'string' && cfg.driver != null && status.driver != cfg.driver)
        push(conflicts, 'driver');
    let phy = type(status.phy) == 'string' ? status.phy : null;
    let bridge_member = path_exists(BRIDGE_LINK);
    let bridge_cfg = cfg.bridge == 'br-lan';
    let network = bridge_member && bridge_cfg ? 'lan' : null;
    let hidden = cfg.ignore_broadcast_ssid != null &&
        cfg.ignore_broadcast_ssid != '' && cfg.ignore_broadcast_ssid != '0';

    let available = ssid != null && channel != null;
    let projectable = available && band != null && htmode != null &&
        country != null && encryption != null && phy == 'phy0' &&
        bridge_member && bridge_cfg && length(conflicts) == 0;

    return {
        schema: 'nx302j-wireless-uci-compat-bridge/v1',
        synthetic: true,
        live_uci: false,
        owner: HOSTAPD_OBJECT,
        available: available,
        projectable: projectable,
        enabled: enabled,
        ssid: ssid,
        channel: channel,
        freq: freq,
        band: band,
        htmode: htmode,
        country: country,
        encryption: encryption,
        hidden: hidden,
        driver: driver,
        phy: phy,
        path_observed: null,
        uci_type: null,
        bridge_member: bridge_member,
        hostapd_bridge: cfg.bridge ?? null,
        network: network,
        radio_alias: RADIO_ALIAS,
        iface_alias: IFACE_ALIAS,
        ifname: IFNAME,
        conflicts: conflicts,
        cannot_masquerade: [
            'radio0/default_radio0 are compatibility aliases, not live UCI sections.',
            'UCI type=mac80211 is not asserted; live hostapd driver is nl80211.',
            'cell_density, uapsd and wps_pushbutton are not exposed as verified fields.',
            'No Wi-Fi key is read or returned by this module.',
            'network=lan is derived from br-lan membership and hostapd bridge=br-lan.',
            'ubus network.wireless remains netifd-owned and must not be replaced.',
            'No write, reload, UCI commit or WLAN module operation is supported.'
        ]
    };
}

export function wireless_status(source) {
    let p = source ?? projection();
    let healthy = p.enabled === true && length(p.conflicts ?? []) == 0 &&
        p.ssid != null && p.channel != null;
    let interfaces = [];
    if (healthy) {
        let iface_config = {
            mode: 'ap',
            device: RADIO_ALIAS,
            ssid: p.ssid,
            encryption: p.encryption,
            disabled: '0'
        };
        if (p.network != null)
            iface_config.network = p.network;
        push(interfaces, {
            section: IFACE_ALIAS,
            ifname: IFNAME,
            up: true,
            config: iface_config
        });
    }
    let result = {};
    result[RADIO_ALIAS] = {
        up: healthy,
        pending: false,
        autostart: true,
        disabled: !healthy,
        retry_setup_failed: false,
        errors: p.available === false ? [{
            code: 'nx_compat_owner_unavailable',
            message: 'hostapd.wlan0 status unavailable'
        }] : [],
        synthetic: true,
        not_netifd: true,
        owner: HOSTAPD_OBJECT,
        config: {
            band: p.band ?? null,
            channel: p.channel == null ? null : '' + p.channel,
            htmode: p.htmode ?? null,
            country: p.country ?? null,
            disabled: healthy ? '0' : '1'
        },
        interfaces: interfaces
    };
    return result;
}

export function standard_hotspot_config(source) {
    let p = source ?? projection();
    if (p.available !== true) {
        return {
            available: false,
            enabled: false,
            read_only: true,
            key_exposed: false
        };
    }
    return {
        available: true,
        read_only: true,
        iface: IFACE_ALIAS,
        radio: RADIO_ALIAS,
        device: RADIO_ALIAS,
        section: IFACE_ALIAS,
        ifname: IFNAME,
        ssid: p.ssid,
        key: null,
        key_exposed: false,
        encryption: p.encryption,
        secured: p.encryption != null && p.encryption != 'none',
        hidden: p.hidden === true,
        enabled: p.enabled === true,
        channel: p.channel == null ? null : '' + p.channel,
        band: p.band,
        freq: p.freq,
        htmode: p.htmode,
        country: p.country,
        qr_revision: null,
        owner: HOSTAPD_OBJECT,
        synthetic: true
    };
}
