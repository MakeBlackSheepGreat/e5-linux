// NX302J standard UCI/netifd hotspot backend.
// Board-only extensions installed as /usr/libexec/nx302j/hotspot-uci.uc.
// Presents the upstream config/set contract and the NX302J UFI/LuCI projection
// on top of the standard wireless.radio0 + wireless.default_radio0 sections.

const fs = require('fs');
const ubus_mod = require('ubus');
const uci_mod = require('uci');

const DEFAULT_IFACE = 'phy0-ap0';
const IFACE = 'wlan0';
const SECTION = 'default_radio0';
const RADIO = 'radio0';
const OWNER = 'hostapd.wlan0';
const STANDARD_UCI = true;
const LEGACY_OWNER = false;
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const UFI_KEYS = {
    action: true,
    SSID: true,
    AuthMode: true,
    EncrypType: true,
    Password: true,
    ApMaxStationNumber: true,
    ApBroadcastDisabled: true,
    ApIsolate: true,
    ChipIndex: true,
    AccessPointIndex: true
};

function whole(value, expression) {
    let matched = match('' + value, expression);
    return matched && matched[0] === '' + value ? matched : null;
}

function uci_cursor() {
    try {
        return uci_mod && uci_mod.cursor ? uci_mod.cursor() : null;
    } catch (error) {
        return null;
    }
}

let ubus_connection = null;

function bus_release() {
    let bus = ubus_connection;
    ubus_connection = null;
    if (bus && type(bus.disconnect) == 'function') {
        try {
            bus.disconnect();
        } catch (error) {}
    }
}

function bus_connect() {
    if (!ubus_connection) {
        try {
            let fresh = ubus_mod && ubus_mod.connect ? ubus_mod.connect() : null;
            if (fresh && type(fresh.call) == 'function')
                ubus_connection = fresh;
        } catch (error) {}
    }
    return ubus_connection;
}

function bus_call(object, method, args) {
    for (let attempt = 0; attempt < 2; attempt++) {
        let bus = bus_connect();
        if (!bus) {
            bus_release();
            return null;
        }
        try {
            let reply = bus.call(object, method, args ?? {});
            if (type(reply) == 'object')
                return reply;
        } catch (error) {}
        bus_release();
    }
    return null;
}

function bus_list() {
    let bus = bus_connect();
    if (!bus)
        return null;
    try {
        let names = bus.list();
        if (type(names) == 'array' || type(names) == 'object')
            return names;
    } catch (error) {}
    bus_release();
    return null;
}

function runtime_ifname(runtime_value) {
    let radio = runtime_value?.[RADIO];
    let interfaces = radio?.interfaces;
    if (type(interfaces) == 'array') {
        for (let indexOffset = 0; indexOffset < length(interfaces); indexOffset++) {
            let entry = interfaces[indexOffset];
            if (type(entry) == 'object' && entry?.section == SECTION &&
                type(entry.ifname) == 'string' && length(entry.ifname))
                return entry.ifname;
        }
    }
    return null;
}

function interface_name(cur, runtime_value) {
    let iface = cur?.get_all('wireless', SECTION);
    if (type(iface?.ifname) == 'string' && length(iface.ifname))
        return iface.ifname;
    let runtime_name = runtime_ifname(runtime_value);
    return runtime_name != null && length(runtime_name) ? runtime_name : DEFAULT_IFACE;
}

function owner_name(ifname) {
    return 'hostapd.' + ifname;
}

function hostapd_object(preferred) {
    if (type(preferred) == 'string' && length(preferred) &&
        bus_call(preferred, 'get_status', {}) != null)
        return preferred;
    let direct = bus_call(OWNER, 'get_status', {});
    if (direct != null) return OWNER;
    let names = bus_list();
    if (type(names) == 'array') {
        for (let i = 0; i < length(names); i++)
            if (substr(names[i], 0, 8) == 'hostapd.' &&
                bus_call(names[i], 'get_status', {}) != null)
                return names[i];
    }
    else if (type(names) == 'object') {
        let listed = keys(names);
        for (let i = 0; i < length(listed); i++)
            if (substr(listed[i], 0, 8) == 'hostapd.' &&
                bus_call(listed[i], 'get_status', {}) != null)
                return listed[i];
    }
    return type(preferred) == 'string' && length(preferred) ? preferred : OWNER;
}

function stat_revision(path) {
    try {
        let st = fs.stat(path);
        if (st) return (st.mtime ?? 0) + ':' + (st.size ?? 0);
    } catch (error) {}
    return null;
}

function integer(value) {
    if (type(value) == 'int')
        return value;
    if (type(value) == 'double' && value == int(value))
        return int(value);
    if (type(value) == 'string' && whole(trim(value), /^[0-9]+$/))
        return int(value, 10);
    return null;
}

function channel_number(value) {
    let number = integer(value);
    return number != null && number > 0 ? number : null;
}

function band_name(wifi) {
    if (type(wifi.band) == 'string' && length(wifi.band))
        return wifi.band;
    let channel = channel_number(wifi.channel);
    if (channel == null)
        return null;
    return channel <= 14 ? '2G' : '5G';
}

function is_2g(wifi) {
    let band = band_name(wifi);
    if (type(band) == 'string' && match(band, /^(2g|2\.4g|bg|g|b)$/i))
        return true;
    let channel = channel_number(wifi.channel);
    return channel != null && channel <= 14;
}

function chip_index(wifi) {
    return is_2g(wifi) ? '0' : '1';
}

function auth_mode_for(encryption, secured) {
    if (!secured || encryption == 'none')
        return 'OPEN';
    if (encryption == 'sae' || encryption == 'sae+ccmp' || encryption == 'sae+ccmp+cmac')
        return 'WPA3PSK';
    if (encryption == 'sae-mixed' || encryption == 'psk2+sae' ||
        encryption == 'sae-mixed+ccmp' || encryption == 'psk2+sae+ccmp')
        return 'WPA2PSKWPA3PSK';
    return 'WPA2PSK';
}

function encryption_for(auth) {
    if (auth == 'OPEN')
        return 'none';
    if (auth == 'WPA2PSK' || auth == 'WPA2(AES)-PSK')
        return 'psk2+ccmp';
    if (auth == 'WPA3PSK')
        return 'sae';
    if (auth == 'WPA2PSKWPA3PSK')
        return 'sae-mixed';
    return null;
}

function current() {
    let cur = uci_cursor(), radio = cur?.get_all('wireless', RADIO);
    let iface = cur?.get_all('wireless', SECTION);
    if (type(radio) != 'object' || type(iface) != 'object') return null;
    let ssid = iface.ssid;
    if (type(ssid) != 'string' || !length(ssid)) return null;
    let key = type(iface.key) == 'string' ? iface.key : '';
    let secured = (iface.encryption != null && iface.encryption != 'none') || length(key) > 0;
    let encryption = type(iface.encryption) == 'string' && length(iface.encryption)
        ? iface.encryption : (secured ? 'psk2' : 'none');
    let max_clients = integer(iface.maxassoc);
    if (max_clients == null || max_clients < 1 || max_clients > 64)
        max_clients = 8;
    let disabled = radio.disabled == '1' || iface.disabled == '1';
    let runtime = bus_call('network.wireless', 'status', {});
    let rstate = runtime?.[RADIO];
    let ifname = interface_name(cur, runtime);
    let owner = hostapd_object(owner_name(ifname));
    let hstate = bus_call(owner, 'get_status', {});
    let up = !disabled && rstate?.up === true &&
        (hstate == null || hstate.status == 'ENABLED' || hstate.state == 'ENABLED');
    let associated = { known: false, clients: [] };
    if (up) {
        let reply = bus_call(owner, 'get_clients', {});
        if (type(reply?.clients) == 'object') {
            let clients = [];
            for (let mac in reply.clients) {
                let item = reply.clients[mac];
                if (type(item) == 'object' && (item.assoc === true || item.authorized === true))
                    push(clients, { mac: lc(mac), via: 'wifi' });
            }
            associated = { known: true, clients: clients };
        }
    }
    let channel = cur.get('wireless', RADIO, 'channel');
    let band = cur.get('wireless', RADIO, 'band');
    let freq = hstate?.freq;
    let num_channel = channel_number(channel);
    if (type(freq) != 'int' && type(freq) != 'double' && num_channel != null)
        freq = num_channel > 14 ? 5000 + num_channel * 5 : 2407 + num_channel * 5;
    return {
        ssid: ssid,
        secured: secured,
        encryption: encryption,
        auth_mode: auth_mode_for(encryption, secured),
        hidden: iface.hidden == '1',
        max_clients: max_clients,
        isolated: iface.isolate == '1',
        up: up,
        channel: channel ?? null,
        band: band ?? null,
        htmode: type(cur.get('wireless', RADIO, 'htmode')) == 'string' ? cur.get('wireless', RADIO, 'htmode') : null,
        country: type(cur.get('wireless', RADIO, 'country')) == 'string' ? cur.get('wireless', RADIO, 'country') : null,
        freq: type(freq) == 'int' || type(freq) == 'double' ? freq : null,
        ifname: ifname,
        owner: owner,
        qr_revision: stat_revision('/etc/config/wireless'),
        error: null,
        clients_known: associated.known,
        clients: associated.clients
    };
}

function read_key() {
    let cur = uci_cursor(), key = cur?.get('wireless', SECTION, 'key');
    return type(key) == 'string' ? key : null;
}

function encode_base64(text) {
    if (type(text) != 'string' || !length(text))
        return '';
    let output = '';
    for (let offset = 0; offset < length(text); offset += 3) {
        let a = ord(text, offset);
        let have_b = offset + 1 < length(text);
        let have_c = offset + 2 < length(text);
        let b = have_b ? ord(text, offset + 1) : 0;
        let c = have_c ? ord(text, offset + 2) : 0;
        output += substr(B64, a >> 2, 1);
        output += substr(B64, ((a & 3) << 4) | (b >> 4), 1);
        output += have_b ? substr(B64, ((b & 15) << 2) | (c >> 6), 1) : '=';
        output += have_c ? substr(B64, c & 63, 1) : '=';
    }
    return output;
}

function decode_base64(text) {
    if (type(text) != 'string' || !length(text) || length(text) % 4 != 0)
        return null;
    let output = '';
    for (let offset = 0; offset < length(text); offset += 4) {
        let a = index(B64, substr(text, offset, 1));
        let b = index(B64, substr(text, offset + 1, 1));
        if (a < 0 || b < 0)
            return null;
        let third = substr(text, offset + 2, 1);
        let fourth = substr(text, offset + 3, 1);
        if (third == '=') {
            if (fourth != '=' || offset + 4 != length(text))
                return null;
            output += chr((a << 2) | (b >> 4));
            continue;
        }
        let c = index(B64, third);
        if (c < 0)
            return null;
        output += chr((a << 2) | (b >> 4));
        if (fourth == '=') {
            if (offset + 4 != length(text))
                return null;
            output += chr(((b & 15) << 4) | (c >> 2));
            continue;
        }
        let d = index(B64, fourth);
        if (d < 0)
            return null;
        output += chr(((b & 15) << 4) | (c >> 2));
        output += chr(((c & 3) << 6) | d);
    }
    return output;
}

function printable_password(value) {
    if (type(value) != 'string' || length(value) < 8 || length(value) > 63)
        return false;
    if (trim(value) != value)
        return false;
    for (let offset = 0; offset < length(value); offset++) {
        let byte = ord(value, offset);
        if (byte < 32 || byte > 126)
            return false;
    }
    return true;
}

function ufi_name(c) {
    return type(c) == 'string' ? c : '';
}

function provided(value) {
    return value != null && (type(value) != 'string' || length(value) > 0);
}

function valid_ssid(value) {
    return type(value) == 'string' && length(value) >= 1 && length(value) <= 32 &&
        trim(value) == value && !match(value, /[[:cntrl:]]/);
}

function state_error(error) {
    return {
        available: false,
        configured: false,
        enabled: false,
        up: false,
        iface: SECTION,
        radio: RADIO,
        device: DEFAULT_IFACE,
        section: SECTION,
        ifname: DEFAULT_IFACE,
        owner: owner_name(DEFAULT_IFACE),
        manager: 'netifd',
        ssid: null,
        secured: false,
        hidden: false,
        encryption: 'none',
        channel: null,
        band: null,
        freq: null,
        qr_revision: null,
        error: error,
        clients_known: false,
        clients: []
    };
}

// One sanitized state record is the common source for UFI, LuCI and the
// information screen. It never contains the PSK.
export function snapshot(c) {
    let wifi = current();
    if (wifi == null)
        return state_error('热点配置不可读');
    return {
        available: true,
        configured: true,
        enabled: wifi.up,
        up: wifi.up,
        iface: SECTION,
        radio: RADIO,
        device: wifi.ifname,
        section: SECTION,
        ifname: wifi.ifname,
        owner: wifi.owner,
        manager: 'netifd',
        ssid: wifi.ssid,
        secured: wifi.secured,
        hidden: wifi.hidden,
        encryption: wifi.encryption,
        auth_mode: wifi.auth_mode,
        max_clients: wifi.max_clients,
        isolated: wifi.isolated,
        channel: wifi.channel,
        band: wifi.band,
        htmode: wifi.htmode,
        country: wifi.country,
        freq: wifi.freq,
        qr_revision: wifi.qr_revision,
        revision: wifi.qr_revision,
        error: wifi.error,
        clients_known: wifi.clients_known,
        clients: wifi.clients
    };
};

// e5-linux e12e6b0 contract used by the information screen, LuCI and UFI-adjacent
// common code.
export function config(c) {
    let state = snapshot(c);
    if (!state.available)
        return { available: false, enabled: false };
    let key = state.secured ? read_key() : null;
    return {
        available: true,
        iface: state.iface,
        radio: state.radio,
        device: state.device,
        ssid: state.ssid,
        key: key,
        encryption: state.encryption,
        secured: state.secured,
        hidden: state.hidden,
        enabled: state.enabled,
        channel: state.channel,
        band: state.band,
        qr_revision: state.qr_revision
    };
};

export function runtime(c) {
    return bus_call('network.wireless', 'status', {});
};

export function sleep_status(c) {
    let reply = bus_call('unisoc.wifi-sleep', 'get', {});
    if (type(reply) != 'object')
        return { available: false, error: 'Wi-Fi 休眠服务不可用' };
    return reply;
};

export function sleep_set(c, minutes) {
    let text = '' + minutes;
    if (!whole(text, /^(0|5|10|30|60|120)$/))
        return { ok: false, error: '休眠时间无效' };
    let reply = bus_call('unisoc.wifi-sleep', 'set', { minutes: int(text, 10) });
    return type(reply) == 'object' ? reply : { ok: false, error: 'Wi-Fi 休眠服务不可用' };
};

export function status(c, runtime_value, selected, device) {
    let state = snapshot(c);
    let ifname = state.available ? state.ifname : DEFAULT_IFACE;
    let owner = state.available ? state.owner : owner_name(ifname);
    if (selected != null && selected != '' && selected != SECTION &&
        selected != RADIO && selected != ifname && selected != IFACE &&
        selected != owner && selected != OWNER)
        return { available: false, up: false, error: '热点配置节不存在或不是 AP' };
    if (device != null && device != '' && device != RADIO &&
        device != ifname && device != IFACE)
        return { available: false, up: false, error: '热点设备不存在' };
    if (!state.available)
        return { available: false, up: false, error: '热点配置不可读' };
    return {
        available: true,
        section: state.section,
        radio: state.radio,
        device: state.device,
        enabled: state.enabled,
        up: state.up,
        pending: false,
        ssid: state.ssid,
        enc: state.encryption,
        hidden: state.hidden ? 1 : 0,
        channel: state.channel,
        band: state.band,
        htmode: state.htmode,
        country: state.country,
        error: state.error,
        clients_known: state.clients_known,
        clients: state.clients
    };
};

export function set(c, on, runtime_value, selected, device, reload) {
    if (type(on) != 'bool')
        return { ok: false, error: 'Invalid hotspot state' };
    let state = snapshot(c);
    let ifname = state.available ? state.ifname : DEFAULT_IFACE;
    let owner = state.available ? state.owner : owner_name(ifname);
    if (selected != null && selected != '' && selected != SECTION &&
        selected != RADIO && selected != ifname && selected != IFACE &&
        selected != owner && selected != OWNER)
        return { ok: false, error: '热点配置节不存在或不是 AP' };
    if (device != null && device != '' && device != RADIO &&
        device != ifname && device != IFACE)
        return { ok: false, error: '热点设备不存在' };
    if (!state.available)
        return { ok: false, error: 'No hotspot configured' };
    let cur = uci_cursor();
    if (!cur) return { ok: false, error: 'Hotspot service unavailable' };
    try {
        cur.set('wireless', RADIO, 'disabled', on ? '0' : '1');
        cur.set('wireless', SECTION, 'disabled', on ? '0' : '1');
        if (!cur.commit('wireless'))
            return { ok: false, error: 'Cannot save hotspot setting' };
        if (system('wifi reload >/dev/null 2>&1') != 0)
            return { ok: false, error: '热点重载失败' };
        return { ok: true, op: 'wifi ' + (on ? 'on' : 'off') };
    } catch (error) {
        return { ok: false, error: '热点状态更新失败' };
    }
};

// UFI-TOOLS query vocabulary used as a protocol clue for UFI Panel. Exported
// for an OpenWrt HTTP/rpcd adapter; no endpoint name is assumed here.
export function ufi_fields(c) {
    let state = snapshot(c);
    if (!state.available)
        return { WiFiModuleSwitch: '0', ResponseList: [] };
    let key = state.secured ? read_key() : '';
    let switch_status = state.up === true ? '1' : '0';
    return {
        WiFiModuleSwitch: switch_status,
        ResponseList: [{
            AccessPointSwitchStatus: switch_status,
            AccessPointIndex: 0,
            ChipIndex: chip_index(state),
            SSID: state.ssid,
            Password: encode_base64(key ?? ''),
            AuthMode: state.auth_mode,
            ApMaxStationNumber: '' + state.max_clients,
            ApBroadcastDisabled: state.hidden ? '1' : '0',
            ApIsolate: state.isolated ? '1' : '0',
            QrImageUrl: '/linux/placeholder.svg'
        }]
    };
};

function apply_changes(state, changes) {
    let cur = uci_cursor();
    if (!cur)
        return { ok: false, error: '热点配置写入不可用' };
    let order = ['ssid', 'encryption', 'key', 'hidden', 'maxassoc', 'isolate'];
    let before = {};
    let applied = [];
    for (let i = 0; i < length(order); i++) {
        let name = order[i];
        if (!exists(changes, name))
            continue;
        let current_value = cur.get('wireless', SECTION, name);
        let old = current_value == null ? '' : '' + current_value;
        let desired = '' + changes[name];
        if (old == desired)
            continue;
        before[name] = old;
        cur.set('wireless', SECTION, name, desired);
        push(applied, name);
    }
    if (!length(applied))
        return { ok: true, applied: [], unchanged: true };
    try {
        if (!cur.commit('wireless')) {
            try { cur.revert('wireless'); } catch (error) {}
            return { ok: false, error: '热点配置保存失败' };
        }
    }
    catch (error) {
        try { cur.revert('wireless'); } catch (revert_error) {}
        return { ok: false, error: '热点配置保存失败' };
    }
    if (system('wifi reload >/dev/null 2>&1') == 0)
        return { ok: true, applied: applied };
    let restore = uci_cursor();
    if (restore) {
        for (let name in before)
            restore.set('wireless', SECTION, name, before[name]);
        try {
            restore.commit('wireless');
            system('wifi reload >/dev/null 2>&1');
        } catch (error) {}
    }
    return { ok: false, error: '热点重载失败' };
};

// Common raw-text update contract for LuCI and other local callers. Password
// remains an in-memory value and is never returned. Omitting password leaves
// the current key unchanged. An identical key is not written again.
export function update(c, changes) {
    if (type(changes) != 'object' || changes == null || type(changes) == 'array')
        return { ok: false, error: '热点更新参数无效' };
    for (let name in changes)
        if (name != 'ssid' && name != 'password')
            return { ok: false, error: '包含不支持的热点字段' };
    if (exists(changes, 'ssid') && !valid_ssid(changes.ssid))
        return { ok: false, error: '热点名称无效' };
    if (exists(changes, 'password') && changes.password != null &&
        type(changes.password) != 'string')
        return { ok: false, error: '热点密码格式无效' };
    let state = snapshot(c);
    if (!state.available)
        return { ok: false, error: 'No hotspot configured' };
    let uci_changes = {};
    if (exists(changes, 'ssid'))
        uci_changes.ssid = changes.ssid;
    if (exists(changes, 'password') && provided(changes.password)) {
        if (!state.secured)
            return { ok: false, error: '开放热点不接受密码' };
        if (!printable_password(changes.password))
            return { ok: false, error: '热点密码格式无效' };
        uci_changes.key = changes.password;
    }
    return apply_changes(state, uci_changes);
};

function set_access_point(c, form) {
    let state = snapshot(c);
    if (!state.available)
        return { ok: false, error: 'No hotspot configured' };
    for (let name in form)
        if (!exists(UFI_KEYS, name))
            return { ok: false, error: '包含不支持的热点字段' };

    let changes = {};
    if (exists(form, 'SSID')) {
        if (!valid_ssid(form.SSID))
            return { ok: false, error: '热点名称无效' };
        if (form.SSID != state.ssid)
            changes.ssid = form.SSID;
    }

    let target_auth = state.auth_mode;
    if (exists(form, 'AuthMode') && provided(form.AuthMode)) {
        let mode = form.AuthMode;
        if (type(mode) != 'string' || encryption_for(mode) == null)
            return { ok: false, error: '热点认证方式无效' };
        target_auth = mode;
    }

    if (exists(form, 'EncrypType') && provided(form.EncrypType)) {
        let enc = form.EncrypType;
        if (type(enc) != 'string' || (target_auth == 'OPEN'
                ? enc != 'NONE'
                : (enc != 'CCMP' && enc != 'AES')))
            return { ok: false, error: '热点加密方式不受支持' };
    }
    let target_encryption = encryption_for(target_auth);
    if (target_encryption == null)
        return { ok: false, error: '热点认证方式无效' };
    if (target_encryption != state.encryption)
        changes.encryption = target_encryption;

    let password = null;
    if (exists(form, 'Password') && form.Password != null && form.Password != '') {
        let encoded = form.Password;
        if (type(encoded) != 'string')
            return { ok: false, error: '热点密码格式无效' };
        password = decode_base64(encoded);
        if (!printable_password(password))
            return { ok: false, error: '热点密码格式无效' };
    }
    let current_key = read_key();
    if (target_auth == 'OPEN') {
        if (current_key != null && current_key != '')
            changes.key = '';
    }
    else {
        if (password != null) {
            if (password != current_key)
                changes.key = password;
        }
        else if (!state.secured || !printable_password(current_key ?? ''))
            return { ok: false, error: '热点密码格式无效' };
    }

    if (exists(form, 'ApMaxStationNumber') && provided(form.ApMaxStationNumber)) {
        let maximum = integer(form.ApMaxStationNumber);
        if (maximum == null || maximum < 1 || maximum > 64)
            return { ok: false, error: '最大客户端数无效' };
        if (maximum != state.max_clients)
            changes.maxassoc = '' + maximum;
    }

    if (exists(form, 'ApBroadcastDisabled') && provided(form.ApBroadcastDisabled)) {
        let broadcast_disabled = integer(form.ApBroadcastDisabled);
        if (broadcast_disabled == null || (broadcast_disabled != 0 && broadcast_disabled != 1))
            return { ok: false, error: '广播状态无效' };
        if ((broadcast_disabled == 1) != state.hidden)
            changes.hidden = broadcast_disabled == 1 ? '1' : '0';
    }

    if (exists(form, 'ApIsolate') && provided(form.ApIsolate)) {
        let isolate = integer(form.ApIsolate);
        if (isolate == null || (isolate != 0 && isolate != 1))
            return { ok: false, error: '客户端隔离设置无效' };
        if ((isolate == 1) != state.isolated)
            changes.isolate = isolate == 1 ? '1' : '0';
    }

    if (exists(form, 'ChipIndex') && provided(form.ChipIndex)) {
        let chip = integer(form.ChipIndex);
        if (chip == null || ('' + chip) != chip_index(state))
            return { ok: false, error: '无线频段切换不受支持' };
    }

    if (exists(form, 'AccessPointIndex') && provided(form.AccessPointIndex)) {
        let access_point = integer(form.AccessPointIndex);
        if (access_point == null || access_point != 0)
            return { ok: false, error: '热点索引无效' };
    }
    return apply_changes(state, changes);
}

// UFI action vocabulary retained by ui_compat.py. The caller owns authentication
// and route selection; this function only validates and delegates to NX.
export function ufi_action(c, form) {
    if (type(form) != 'object')
        return { ok: false, error: '热点操作参数无效' };
    if (form.action == 'switchWiFiModule') {
        let state = integer(form.SwitchOption);
        if (state == null || (state != 0 && state != 1))
            return { ok: false, error: '热点开关参数无效' };
        let result = set(c, state == 1);
        return result.ok ? { ok: true, result: 'success' } : result;
    }
    if (form.action == 'switchWiFiChip') {
        let chip = form.ChipEnum;
        if (type(chip) != 'string' || (chip != 'chip1' && chip != 'chip2'))
            return { ok: false, error: '无线频段参数无效' };
        let state = snapshot(c);
        if (!state.available)
            return { ok: false, error: 'No hotspot configured' };
        let requested = chip == 'chip1' ? '0' : '1';
        if (requested != chip_index(state))
            return { ok: false, error: '无线频段切换不受支持' };
        let result = set(c, true);
        return result.ok ? { ok: true, result: 'success' } : result;
    }
    if (form.action == 'setAccessPointInfo') {
        let result = set_access_point(c, form);
        return result.ok ? { ok: true, result: 'success', applied: result.applied } : result;
    }
    return { ok: false, error: '不支持的热点操作' };
};

function kano_security_name(encryption) {
    let enc = lc(type(encryption) == 'string' ? encryption : '');
    if (enc == '' || enc == 'none')
        return 'open';
    if (enc == 'sae' || enc == 'sae+ccmp' || enc == 'sae+ccmp+cmac')
        return 'wpa3';
    if (enc == 'sae-mixed' || enc == 'psk2+sae' || enc == 'sae-mixed+ccmp' ||
        enc == 'psk2+sae+ccmp' || enc == 'psk-mixed')
        return 'wpa3-transition';
    if (enc == 'owe' || enc == 'owe-transition')
        return 'owe';
    return 'wpa2';
}

function kano_security_encryption(security) {
    let sec = lc(trim(type(security) == 'string' ? security : ''));
    if (sec == 'open') return 'none';
    if (sec == 'wpa2') return 'psk2';
    if (sec == 'wpa3-transition' || sec == 'wpa2wpa3') return 'sae-mixed';
    if (sec == 'wpa3') return 'sae';
    if (sec == 'owe') return 'owe';
    return null;
}

function kano_band_name(state) {
    let band = lc(type(state.band) == 'string' ? state.band : '');
    if (band == '5g' || band == 'a') return '5';
    if (band == '2g' || band == 'g' || band == 'b') return '2';
    let channel = integer(state.channel);
    return channel != null && channel > 14 ? '5' : '2';
}

function kano_bandwidth_name(htmode) {
    let mode = uc(type(htmode) == 'string' ? htmode : '');
    if (match(mode, /160/)) return '160';
    if (match(mode, /80/)) return '80';
    if (match(mode, /40/)) return '40';
    if (match(mode, /20/)) return '20';
    return 'auto';
}

export function kano_status(c) {
    let state = snapshot(c);
    if (!state.available)
        return { available: false, error: state.error || '热点配置不可读' };
    let cfg = config(c);
    let mode = uc(type(state.htmode) == 'string' ? state.htmode : '');
    let bandwidth = kano_bandwidth_name(state.htmode);
    let channel = state.channel == null ? 'auto' : '' + state.channel;
    let bssid = '';
    try {
        bssid = trim(fs.readfile('/sys/class/net/' + state.ifname + '/address') || '');
    } catch (error) {}
    return {
        available: true,
        status: {
            state: state.up ? 'enabled' : 'disabled',
            enabled: state.up,
            ssid: state.ssid,
            passphrase: state.secured ? (cfg.key || '') : '',
            security: kano_security_name(state.encryption),
            bands: [kano_band_name(state)],
            channels: [channel],
            max_bandwidth: bandwidth,
            runtime_channel: channel,
            runtime_frequency_mhz: state.freq == null ? null : state.freq,
            runtime_bandwidth: bandwidth,
            runtime_center_channel: null,
            hidden: state.hidden,
            max_clients: state.max_clients,
            auto_shutdown: false,
            shutdown_timeout_ms: 0,
            mac_randomization: 'none',
            bssid: bssid,
            wifi6: substr(mode, 0, 2) == 'HE',
            wifi7: substr(mode, 0, 3) == 'EHT',
            country: state.country || 'CN'
        },
        capabilities: {
            band_2g: true,
            band_5g: true,
            band_6g: false,
            band_60g: false
        }
    };
}

export function kano_set(c, on) {
    if (type(on) != 'bool')
        return { ok: false, error: '热点开关参数无效' };
    let state = snapshot(c);
    if (!state.available)
        return { ok: false, error: 'No hotspot configured' };
    let cur = uci_cursor();
    if (!cur)
        return { ok: false, error: '热点状态写入不可用' };
    cur.set('wireless', RADIO, 'disabled', on ? '0' : '1');
    cur.set('wireless', SECTION, 'disabled', on ? '0' : '1');
    if (!cur.commit('wireless')) {
        try { cur.revert('wireless'); } catch (error) {}
        return { ok: false, error: 'Cannot save hotspot setting' };
    }
    system('(sleep 1; ubus call network reload >/dev/null 2>&1 || wifi reload >/dev/null 2>&1) &');
    return { ok: true, state: on ? 'enabled' : 'disabled', enabled: on };
}

function kano_printable_password(value) {
    if (type(value) != 'string' || length(value) < 8 || length(value) > 63)
        return false;
    for (let offset = 0; offset < length(value); offset++) {
        let byte = ord(value, offset);
        if (byte < 32 || byte > 126)
            return false;
    }
    return true;
}

export function kano_configure(c, body) {
    if (type(body) != 'object' || body == null || type(body) == 'array')
        return { ok: false, error: '热点配置参数无效' };
    let allowed = {
        ssid: true, security: true, passphrase: true, hidden: true,
        max_clients: true, band: true, channel: true, max_bandwidth: true,
        country: true, restart: true
    };
    let count = 0;
    for (let name in body) {
        if (!exists(allowed, name))
            return { ok: false, error: '包含不支持的热点字段' };
        count++;
    }
    if (!count)
        return { ok: false, error: '至少提供一项配置' };
    let state = snapshot(c);
    if (!state.available)
        return { ok: false, error: 'No hotspot configured' };
    let cur = uci_cursor();
    if (!cur)
        return { ok: false, error: '热点配置写入不可用' };

    let restart = false;
    if (exists(body, 'restart')) {
        if (type(body.restart) != 'bool')
            return { ok: false, error: 'restart 参数无效' };
        restart = body.restart;
    }

    let changes = [];
    let effective_encryption = c.get('wireless', SECTION, 'encryption') || 'psk2';
    if (exists(body, 'security')) {
        let encryption = kano_security_encryption(body.security);
        if (encryption == null)
            return { ok: false, error: '不支持的 security 模式' };
        effective_encryption = encryption;
        if ((c.get('wireless', SECTION, 'encryption') || '') != encryption)
            push(changes, { section: SECTION, name: 'encryption', value: encryption });
    }
    if (exists(body, 'ssid')) {
        if (!valid_ssid(body.ssid))
            return { ok: false, error: '热点名称无效' };
        if (body.ssid != (c.get('wireless', SECTION, 'ssid') || ''))
            push(changes, { section: SECTION, name: 'ssid', value: body.ssid });
    }
    if (exists(body, 'passphrase')) {
        if (type(body.passphrase) != 'string')
            return { ok: false, error: 'Wi-Fi 密码格式无效' };
        if (effective_encryption != 'none' && effective_encryption != 'owe')
            if (!kano_printable_password(body.passphrase))
                return { ok: false, error: 'Wi-Fi 密码长度需为 8~63 字符' };
        if (body.passphrase != (c.get('wireless', SECTION, 'key') || ''))
            push(changes, { section: SECTION, name: 'key', value: body.passphrase });
    }
    if (exists(body, 'hidden')) {
        if (type(body.hidden) != 'bool')
            return { ok: false, error: 'hidden 参数无效' };
        let hidden = body.hidden ? '1' : '0';
        if ((c.get('wireless', SECTION, 'hidden') || '0') != hidden)
            push(changes, { section: SECTION, name: 'hidden', value: hidden });
    }
    if (exists(body, 'max_clients')) {
        let maximum = integer(body.max_clients);
        if (maximum == null || maximum < 1 || maximum > 128)
            return { ok: false, error: 'max_clients 范围 1~128' };
        if ('' + maximum != '' + (c.get('wireless', SECTION, 'maxassoc') || state.max_clients))
            push(changes, { section: SECTION, name: 'maxassoc', value: '' + maximum });
    }
    if (exists(body, 'band')) {
        let band = lc(trim('' + body.band));
        let uci_band = null;
        if (band == '2' || band == '2g') uci_band = '2g';
        else if (band == '5' || band == '5g') uci_band = '5g';
        else return { ok: false, error: '热点频段无效' };
        if ((c.get('wireless', RADIO, 'band') || '') != uci_band)
            push(changes, { section: RADIO, name: 'band', value: uci_band });
    }
    if (exists(body, 'channel')) {
        let channel = lc(trim('' + body.channel));
        if (channel != 'auto') {
            let number = integer(channel);
            if (number == null || number < 1 || number > 196)
                return { ok: false, error: '热点信道无效' };
            channel = '' + number;
        }
        if ('' + (c.get('wireless', RADIO, 'channel') || '') != channel)
            push(changes, { section: RADIO, name: 'channel', value: channel });
    }
    if (exists(body, 'max_bandwidth')) {
        let bandwidth = lc(trim('' + body.max_bandwidth));
        if (bandwidth != 'auto') {
            if (bandwidth != '20' && bandwidth != '40' &&
                bandwidth != '80' && bandwidth != '160')
                return { ok: false, error: '最大频宽无效' };
            let current = uc(c.get('wireless', RADIO, 'htmode') || 'VHT80');
            let prefix = substr(current, 0, 2) == 'HE' ? 'HE' :
                (substr(current, 0, 3) == 'VHT' ? 'VHT' : 'HT');
            if (prefix == 'HT' && (bandwidth == '80' || bandwidth == '160'))
                prefix = 'VHT';
            let target = prefix + bandwidth;
            if ('' + (c.get('wireless', RADIO, 'htmode') || '') != target)
                push(changes, { section: RADIO, name: 'htmode', value: target });
        }
    }
    let country_out = '';
    if (exists(body, 'country')) {
        if (type(body.country) != 'string')
            return { ok: false, error: '国家码无效' };
        let country = uc(trim(body.country));
        if (!whole(country, /^(AUTO|[A-Z]{2})$/))
            return { ok: false, error: '国家码无效' };
        let current = c.get('wireless', RADIO, 'country');
        if (country == 'AUTO') {
            if (current != null)
                push(changes, { section: RADIO, name: 'country', remove: true });
            country_out = 'auto';
        } else {
            if (current != country)
                push(changes, { section: RADIO, name: 'country', value: country });
            country_out = lc(country);
        }
    }

    if (!length(changes)) {
        if (restart)
            system('(sleep 1; ubus call network reload >/dev/null 2>&1 || wifi reload >/dev/null 2>&1) &');
        return {
            ok: true,
            changed: [],
            restart: restart,
            country: country_out
        };
    }

    let backup = [];
    for (let indexOffset = 0; indexOffset < length(changes); indexOffset++) {
        let change = changes[indexOffset];
        let old = c.get('wireless', change.section, change.name);
        push(backup, {
            section: change.section, name: change.name,
            had: old != null, old: old
        });
        if (change.remove === true)
            cur.delete('wireless', change.section, change.name);
        else
            cur.set('wireless', change.section, change.name, change.value);
    }
    if (!cur.commit('wireless')) {
        try { cur.revert('wireless'); } catch (error) {}
        return { ok: false, error: '热点配置保存失败' };
    }
    let rc = 0;
    try {
        rc = system('(sleep 1; ubus call network reload >/dev/null 2>&1 || wifi reload >/dev/null 2>&1) &');
    } catch (error) {
        rc = 1;
    }
    if (rc != 0) {
        let restore = uci_cursor();
        if (restore) {
            for (let indexOffset = 0; indexOffset < length(backup); indexOffset++) {
                let item = backup[indexOffset];
                if (item.had)
                    restore.set('wireless', item.section, item.name, item.old);
                else
                    restore.delete('wireless', item.section, item.name);
            }
            try { restore.commit('wireless'); } catch (error) {}
        }
        return { ok: false, error: '热点重载失败' };
    }
    return {
        ok: true,
        changed: map(changes, (change) => change.name),
        restart: true,
        country: country_out
    };
};
