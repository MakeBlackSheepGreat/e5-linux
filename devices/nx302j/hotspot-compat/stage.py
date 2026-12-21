#!/usr/bin/env python3
"""Stage the upstream hotspot owner and NX302J board-only UCI extensions.

The target is an explicit offline OpenWrt root. This program does not call the
network, adb, ssh, ubus, uci, systemctl, or any device service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tempfile


def _replace_file(source, target):
    """Atomic replace on POSIX, copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != 'nt':
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
PROFILE = 'nx302j'
PROFILE_MARKER = 'etc/e5/device-profile'
HOTSPOT = 'usr/libexec/unisoc-modem/hotspot.uc'
HOTSPOT_BOARD = 'usr/libexec/nx302j/hotspot-uci.uc'
COMMON_API = 'usr/share/e5-infoscreen/api.uc'
E5_DASH = 'usr/share/ucode/e5/dash.uc'
LUCI_WIRELESS = 'www/luci-static/resources/view/network/wireless.js'
LUCI_MENU = 'usr/share/luci/menu.d/luci-mod-network.json'
LUCI_ACL = 'usr/share/rpcd/acl.d/luci-mod-network.json'
HOTSPOT_RPC = 'usr/libexec/unisoc-modem/hotspot-rpc.uc'
RPCD_HOTSPOT = 'usr/libexec/rpcd/nxhotspot'
LUCI_VIEW = 'www/luci-static/resources/view/network/nx-hotspot.js'
LUCI_MENU_APP = 'usr/share/luci/menu.d/luci-app-nx-hotspot.json'
MARKER = 'NX302J_STANDARD_UCI_HOTSPOT_V1'
LEGACY_MARKER = 'NX302J_HOTSPOT_COMPAT_V1'
LUCI_MARKER = 'NX302J_HOTSPOT_LUCI_V1'
LUCI_VIEW_MARKER = 'NX302J_HOTSPOT_LUCI_VIEW_V1'
RPC_MARKER = 'NX302J_HOTSPOT_RPC_V1'

UPSTREAM_HOTSPOT_SOURCE = (
    E5_ROOT
    / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
)
UPSTREAM_COMMON_API_SOURCE = (
    E5_ROOT / 'devices/common/infoscreen/base/api.uc'
)
UPSTREAM_E5_DASH_SOURCE = (
    E5_ROOT
    / 'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'
)

# Upstream and shared staged LF bytes pinned by this checkout.
UPSTREAM_HOTSPOT_SHA256 = {
    '8db507751e195a72d3b9fadcba795e925832c15df78e900457e551cdd60d2edf':
        'e5-linux-e12e6b0',
}
UPSTREAM_COMMON_API_SHA256 = {
    'd436c4444b6c421fa8834bf72c90f27ab7ca537e39a1eee7f7d427273541bb45':
        'e5-linux-e12e6b0 base api.uc',
    'b0e9b0170c42193d728015766bf266ba69ba06393ad5dbcd2ef58d1db67f5b4e':
        'devices/common/infoscreen/stage.py staged api.uc',
    '69d0ec1139f194ad811c76b4cee55d8596a9d52411c11420dad05c11a68381a3':
        'tools/nx-display/build_native_ui.py staged NX api.uc',
}
UPSTREAM_E5_DASH_SHA256 = {
    '78710ad393829c13ae6cc5e6dd071499a25a1456f782eec341ab756b02f76443':
        'e5-linux-e12e6b0',
}
LEGACY_NX_HOTSPOT_SHA256 = {
    '7bfe14d07ad7233830b0c9fe52a3285722fcf37fb27c848d3ba76212284ca9e5':
        'NX302J standard-uci template installed at upstream path',
}
LEGACY_PATCHED_COMMON_API_SHA256 = (
    'c6fc2e2d126c5b3e264cf4fc86be3802bc75d17d694fcb758ce18ab911ae677f'
)
LEGACY_PATCHED_STAGED_COMMON_API_SHA256 = (
    'b43f2b79f120620c0446ce10b2ab78a4cec1b2076bf4795c435815d2301ad0db'
)
LEGACY_PATCHED_E5_DASH_SHA256 = (
    '12053e889936343806741d714d5165eeb6f89f9baf9fbd74d9e44b32752ae037'
)

UPSTREAM_LUCI_WIRELESS_SHA256 = {
    'ba2be366d1e42afb6c7473a09f0bbb12f0ac22593241c26b3ce8f6dea766828e':
        'openwrt-25.12.5-nx302j-c13',
    'd4b900adecfb8ea619a860c00cf5137a5f1e57dbd5915ed4ad1351a7d4fb3d6e':
        'openwrt-25.12.5 luci-mod-network current',
    '56dc3619bf12dee572270f52275f9d83afbed208a81ae082fc7f6a54096c3214':
        'openwrt-25.12.5 luci-mod-network current with e5 wifi-ciphers UI patch',
}
UPSTREAM_LUCI_MENU_SHA256 = {
    '8a21b253587d246218c1614d576d4001c451b69b63c920cdb3e0663e3aeb77f4':
        'openwrt-25.12.5-nx302j-c13',
}
UPSTREAM_LUCI_ACL_SHA256 = {
    '38ba28adae3cfd5fc9241b7abacc8b441078cc9ff57da70a85241fdaa63b426b':
        'openwrt-25.12.5-nx302j-c13',
}
PATCHED_LUCI_WIRELESS_SHA256 = (
    'b8c51ac0b452b0608eb20952c6830227f65a98c4931a582f8c4dc7a55fb77bb2'
)
PATCHED_LUCI_WIRELESS_SHA256S = frozenset((
    PATCHED_LUCI_WIRELESS_SHA256,
    '303f2ab9bb5ab07021bceca2ecdee96b86c3b6c923d0a332ffbec415cf74a6b4',
    '8250fb76081dccf30745904dbdba448f102119aa54ac4dd526ca9a75ed6c6783',
))
PATCHED_LUCI_MENU_SHA256 = (
    '3f5088b561712783126d4640aa4a52ebbf60d5163b62484277092818bdc7144b'
)
PATCHED_LUCI_ACL_SHA256 = (
    '59792406c1d67a25a1d02e1039cf9d433e40b28cd37390e862fc39a8b2c75f3e'
)

API_OLD = """function wifi_status() {
\tlet cfg = wifi_config();
\tlet st = ubus_call('network.wireless', 'status')?.[cfg.radio];
"""
API_NEW = """// NX302J_STANDARD_UCI_HOTSPOT_V1: the UCI/netifd hotspot owner is authoritative.
function wifi_status() {
\tlet cfg = wifi_config();
\tlet st = hotspot.runtime()?.[cfg.radio];
"""

DASH_OLD = """function wifi_status(c,runtime) {
    let ap=hotspot.config(c), radio=runtime?.[ap.radio], live=null;
"""
DASH_NEW = """// NX302J_STANDARD_UCI_HOTSPOT_V1: use the UCI/netifd hotspot runtime.
function wifi_status(c,runtime) {
    let ap=hotspot.config(c), radio=hotspot.runtime()?.[ap.radio], live=null;
"""

LUCI_INSERT_OLD = "const isReadonlyView=!L.hasViewPermission();"
LUCI_INSERT_NEW = """const isReadonlyView=!L.hasViewPermission();
// NX302J_HOTSPOT_LUCI_V1
const callNxHotspotStatus=rpc.declare({object:'nxhotspot',method:'status',expect:{}});function createNxHotspot(status){const channel=status.channel??null;const frequency=(status.freq!=null&&status.freq>0)?Number((status.freq/1000).toFixed(3)):null;const encryption=status.secured?'WPA2-PSK':_('None');const network={isNxHotspot:true,getName:()=>'nx_ap0',getWifiDeviceName:()=>'wlan0',getID:()=>0,get:opt=>opt=='disabled'?(status.up?'0':'1'):null,isUp:()=>status.up===true,getMode:()=>'ap',getActiveMode:()=>'Master',getActiveModeI18n:()=>_('Access Point'),getSSID:()=>status.ssid||'',getActiveSSID:()=>status.ssid||'',getBSSID:()=>null,getActiveBSSID:()=>null,getActiveEncryption:()=>encryption,getChannel:()=>channel,getFrequency:()=>frequency,getBitRate:()=>null,getSignal:()=>0,getNoise:()=>0,getSignalPercent:()=>status.up?100:-1,getTXPower:()=>null,getCountryCode:()=>'00',getIfname:()=>'wlan0',getNetworkNames:()=>[],getNetworks:()=>[],getVlans:()=>[],getAssocList:()=>Promise.resolve([]),isClientDisconnectSupported:()=>false,getShortName:()=>'%s "%s"'.format(_('Access Point'),status.ssid||'wlan0'),getI18n:()=>'%s "%s" (wlan0)'.format(_('Wireless Network'),status.ssid||'wlan0')};const radio={isNxHotspot:true,getName:()=>'wlan0',getI18n:()=>'NX302J standalone Wi-Fi',isUp:()=>status.up===true,getWifiNetworks:()=>Promise.resolve([network]),getChannel:()=>channel,getFrequency:()=>frequency,getBitRate:()=>null,getSignal:()=>0,getNoise:()=>0,getSignalPercent:()=>status.up?100:-1};return {radio:radio,network:network};}"""

LUCI_STATUS_OLD = (
    "const disabled=(radioNet.get('disabled')=='1'||uci.get('wireless',"
    "radioNet.getWifiDeviceName(),'disabled')=='1');const is_assoc=(bssid&&"
    "bssid!='00:00:00:00:00:00'&&channel&&mode!='Unknown'&&!disabled);"
)
LUCI_STATUS_NEW = (
    "const is_nx=radioNet.isNxHotspot===true;const disabled=(radioNet.get("
    "'disabled')=='1'||uci.get('wireless',radioNet.getWifiDeviceName(),"
    "'disabled')=='1');const is_assoc=is_nx?(radioNet.isUp()&&channel!=null&&"
    "mode!='Unknown'):(bssid&&bssid!='00:00:00:00:00:00'&&channel&&"
    "mode!='Unknown'&&!disabled);"
)
LUCI_STATUS_TEXT_OLD = """else if(!is_assoc)
status_text=E('em',disabled?_('Wireless is disabled'):_('Wireless is not associated'));return L.itemlist"""
LUCI_STATUS_TEXT_NEW = """else if(is_nx&&radioNet.isUp())
status_text=E('em',_('Managed by NX302J standard UCI hotspot'));else if(!is_assoc)
status_text=E('em',disabled?_('Wireless is disabled'):_('Wireless is not associated'));return L.itemlist"""
LUCI_ENCRYPTION_OLD = (
    "_('Encryption'),(!changecount&&is_assoc)?radioNet.getActiveEncryption()"
    "??_('None'):null,'',status_text"
)
LUCI_ENCRYPTION_NEW = (
    "_('Encryption'),(is_nx||(!changecount&&is_assoc))?"
    "radioNet.getActiveEncryption()??_('None'):null,'',status_text"
)
LUCI_BUTTONS_OLD = (
    "btns[0].disabled=isReadonlyView||busy;btns[1].disabled="
    "(isReadonlyView&&radioDev)||busy;btns[2].disabled=isReadonlyView||busy;"
)
LUCI_BUTTONS_NEW = (
    "btns.forEach(function(btn){btn.disabled=isReadonlyView||busy;});"
)
LUCI_LOAD_OLD = (
    "s.load=function(){return network.getWifiDevices().then(L.bind(function("
    "radios){this.radios=radios.sort(function(a,b){return a.getName()>b."
    "getName();});const tasks=[];radios.forEach(radio=>{tasks.push(radio."
    "getWifiNetworks());});return Promise.all(tasks);},this)).then(L.bind("
    "function(data){this.wifis=[];data.forEach(d=>{this.wifis.push.apply(this."
    "wifis,d);});},this));};"
)
LUCI_LOAD_NEW = (
    "s.load=function(){return Promise.all([network.getWifiDevices(),"
    "callNxHotspotStatus().catch(function(){return null;})]).then(L.bind("
    "function(values){this.radios=values[0].sort(function(a,b){return a."
    "getName()>b.getName();});const tasks=[];this.radios.forEach(radio=>{"
    "tasks.push(radio.getWifiNetworks());});return Promise.all(tasks).then("
    "L.bind(function(data){this.wifis=[];data.forEach(d=>{this.wifis.push."
    "apply(this.wifis,d);});const nx=values[1];if(nx&&nx.available===true&&!"
    "this.radios.some(r=>r.getName()=='wlan0')&&!this.wifis.some(w=>w."
    "getWifiDeviceName()=='wlan0')){const pair=createNxHotspot(nx);this.radios."
    "push(pair.radio);this.wifis.push(pair.network);}},this));},this));};"
)
LUCI_ACTIONS_OLD = (
    "s.renderRowActions=function(section_id){const inst=this."
    "lookupRadioOrNetwork(section_id);let btns;if(inst.getWifiNetworks){"
)
LUCI_ACTIONS_NEW = (
    "s.renderRowActions=function(section_id){const inst=this."
    "lookupRadioOrNetwork(section_id);let btns;if(inst.isNxHotspot){btns=["
    "E('button',{'class':'cbi-button cbi-button-action important','title':_("
    "'Manage the NX302J standalone hotspot'),'click':function(ev){ev."
    "preventDefault();window.location.href=L.url('admin/network/nx-hotspot');}},"
    "_('Manage hotspot'))];}else if(inst.getWifiNetworks){"
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lf_bytes(raw: bytes) -> bytes:
    return raw.replace(b'\r\n', b'\n')


def _decode_lf(raw: bytes, label: str) -> str:
    if not raw or b'\x00' in raw:
        raise ValueError(label + ' is empty or contains NUL bytes')
    try:
        return raw.decode('utf-8').replace('\r\n', '\n')
    except UnicodeDecodeError as exc:
        raise ValueError(label + ' is not UTF-8') from exc


def _template_bytes() -> bytes:
    template = HERE / 'hotspot-standard-uci.uc'
    if template.is_symlink() or not template.is_file():
        raise ValueError('missing hotspot-standard-uci.uc template')
    text = _decode_lf(template.read_bytes(), 'hotspot-standard-uci.uc template')
    if 'NX302J standard UCI/netifd hotspot backend.' not in text:
        raise ValueError('hotspot-standard-uci.uc template marker mismatch')
    if not text.endswith('\n'):
        text += '\n'
    return text.encode('utf-8')


def _pinned_lf_source(path: Path, known: dict[str, str], label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError('missing upstream ' + label + ' source')
    normalized = _lf_bytes(path.read_bytes())
    digest = _sha256(normalized)
    if digest not in known:
        raise ValueError('unknown upstream ' + label + ' source sha256: ' + digest)
    return normalized


def _upstream_hotspot_bytes() -> bytes:
    return _pinned_lf_source(
        UPSTREAM_HOTSPOT_SOURCE,
        UPSTREAM_HOTSPOT_SHA256,
        'hotspot.uc',
    )


def _upstream_common_api_bytes() -> bytes:
    return _pinned_lf_source(
        UPSTREAM_COMMON_API_SOURCE,
        UPSTREAM_COMMON_API_SHA256,
        'common api.uc',
    )


def _upstream_e5_dash_bytes() -> bytes:
    return _pinned_lf_source(
        UPSTREAM_E5_DASH_SOURCE,
        UPSTREAM_E5_DASH_SHA256,
        'e5 dash.uc',
    )


def _inspect_hotspot(raw: bytes, template: bytes, upstream: bytes) -> str:
    normalized = _lf_bytes(raw)
    if normalized == upstream:
        return 'upstream'
    if normalized == template:
        return 'nx-template'
    digest = _sha256(normalized)
    if digest in LEGACY_NX_HOTSPOT_SHA256:
        return 'nx-template'
    text = _decode_lf(normalized, 'installed hotspot.uc')
    if MARKER in text or 'NX302J standard UCI/netifd hotspot backend.' in text:
        raise ValueError('hotspot.uc marker has unknown content')
    if digest in UPSTREAM_HOTSPOT_SHA256:
        return 'upstream'
    raise ValueError('unknown hotspot.uc source sha256: ' + digest)


def _replace_block(text: str, old: str, new: str, label: str) -> str:
    new_count = text.count(new)
    if new_count == 1:
        return text
    if new_count:
        raise ValueError('duplicate NX302J hotspot marker in ' + label)
    old_count = text.count(old)
    if old_count != 1:
        raise ValueError('unrecognized ' + label + ' hotspot anchor')
    return text.replace(old, new, 1)


def restore_common_api(raw: bytes) -> tuple[bytes, bool]:
    normalized = _lf_bytes(raw)
    digest = _sha256(normalized)
    if digest in UPSTREAM_COMMON_API_SHA256:
        return normalized, raw != normalized
    text = _decode_lf(normalized, COMMON_API)
    if MARKER in text:
        if text.count(API_NEW) != 1 or text.count(MARKER) != 1:
            raise ValueError('common api.uc hotspot marker has unknown content')
        restored = text.replace(API_NEW, API_OLD, 1).encode('utf-8')
        if _sha256(restored) not in UPSTREAM_COMMON_API_SHA256:
            raise ValueError('common api.uc hotspot marker has unknown content')
        return restored, True
    raise ValueError('unknown common api.uc source sha256: ' + digest)


def _legacy_patched_e5_dash(canonical: bytes) -> bytes:
    text = canonical.decode('utf-8')
    if text.count(MARKER) != 0 or text.count(DASH_OLD) != 1:
        raise ValueError('cannot recognize legacy patched e5 dash.uc')
    patched = text.replace(DASH_OLD, DASH_NEW, 1).encode('utf-8')
    if _sha256(patched) != LEGACY_PATCHED_E5_DASH_SHA256:
        raise ValueError('legacy patched e5 dash.uc hash mismatch')
    return patched


def restore_e5_dash(raw: bytes) -> tuple[bytes, bool]:
    canonical = _upstream_e5_dash_bytes()
    normalized = _lf_bytes(raw)
    if normalized == canonical:
        return canonical, raw != canonical
    digest = _sha256(normalized)
    if digest == LEGACY_PATCHED_E5_DASH_SHA256:
        if normalized != _legacy_patched_e5_dash(canonical):
            raise ValueError('e5 dash.uc hotspot marker has unknown content')
        return canonical, True
    text = _decode_lf(normalized, E5_DASH)
    if MARKER in text:
        raise ValueError('e5 dash.uc hotspot marker has unknown content')
    raise ValueError('unknown e5 dash.uc source sha256: ' + digest)


def patch_common_api(raw: bytes) -> bytes:
    """Compatibility wrapper: restore the upstream file without patching it."""
    return restore_common_api(raw)[0]


def patch_e5_dash(raw: bytes) -> bytes:
    """Compatibility wrapper: restore the upstream file without patching it."""
    return restore_e5_dash(raw)[0]


def patch_luci_wireless(raw: bytes) -> bytes:
    text = _decode_lf(raw, LUCI_WIRELESS)
    digest = _sha256(text.encode('utf-8'))
    if LUCI_MARKER in text:
        if digest not in PATCHED_LUCI_WIRELESS_SHA256S:
            raise ValueError('patched wireless.js marker has unknown content')
        return text.encode('utf-8')
    if digest not in UPSTREAM_LUCI_WIRELESS_SHA256:
        raise ValueError('unknown wireless.js source sha256: ' + digest)
    replacements = (
        (LUCI_INSERT_OLD, LUCI_INSERT_NEW, 'wireless.js view state'),
        (LUCI_STATUS_OLD, LUCI_STATUS_NEW, 'wireless.js network status'),
        (LUCI_STATUS_TEXT_OLD, LUCI_STATUS_TEXT_NEW, 'wireless.js status text'),
        (LUCI_ENCRYPTION_OLD, LUCI_ENCRYPTION_NEW, 'wireless.js encryption'),
        (LUCI_BUTTONS_OLD, LUCI_BUTTONS_NEW, 'wireless.js row buttons'),
        (LUCI_LOAD_OLD, LUCI_LOAD_NEW, 'wireless.js load'),
        (LUCI_ACTIONS_OLD, LUCI_ACTIONS_NEW, 'wireless.js row actions'),
    )
    for old, new, label in replacements:
        if text.count(old) != 1:
            raise ValueError('unrecognized ' + label + ' hotspot anchor')
        text = text.replace(old, new, 1)
    if text.count(LUCI_MARKER) != 1:
        raise ValueError('wireless.js hotspot marker mismatch')
    encoded = text.encode('utf-8')
    if _sha256(encoded) not in PATCHED_LUCI_WIRELESS_SHA256S:
        raise ValueError('patched wireless.js hash mismatch')
    return encoded


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent='\t') + '\n'
    ).encode('utf-8')


def patch_luci_menu(raw: bytes) -> bytes:
    text = _decode_lf(raw, LUCI_MENU)
    digest = _sha256(text.encode('utf-8'))
    if digest == PATCHED_LUCI_MENU_SHA256:
        return text.encode('utf-8')
    if digest not in UPSTREAM_LUCI_MENU_SHA256:
        raise ValueError('unknown luci-mod-network menu source sha256: ' + digest)
    try:
        menu = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError('invalid luci-mod-network menu JSON') from exc
    try:
        depends = menu['admin/network/wireless']['depends']
    except (KeyError, TypeError):
        raise ValueError('unrecognized standard wireless menu entry') from None
    if not isinstance(depends, dict):
        raise ValueError('invalid standard wireless menu dependencies')
    depends.pop('uci', None)
    depends['acl'] = ['luci-mod-network-config']
    encoded = _json_bytes(menu)
    if _sha256(encoded) != PATCHED_LUCI_MENU_SHA256:
        raise ValueError('patched luci-mod-network menu hash mismatch')
    return encoded


def patch_luci_acl(raw: bytes) -> bytes:
    text = _decode_lf(raw, LUCI_ACL)
    digest = _sha256(text.encode('utf-8'))
    if digest == PATCHED_LUCI_ACL_SHA256:
        return text.encode('utf-8')
    if digest not in UPSTREAM_LUCI_ACL_SHA256:
        raise ValueError('unknown luci-mod-network ACL source sha256: ' + digest)
    try:
        acl = json.loads(text)
        role = acl['luci-mod-network-config']
        role['read']['ubus']['nxhotspot'] = ['status']
        role['write']['ubus']['nxhotspot'] = ['set', 'update']
    except (json.JSONDecodeError, KeyError, TypeError):
        raise ValueError('unrecognized luci-mod-network ACL structure') from None
    encoded = _json_bytes(acl)
    if _sha256(encoded) != PATCHED_LUCI_ACL_SHA256:
        raise ValueError('patched luci-mod-network ACL hash mismatch')
    return encoded


def _optional_template(filename: str, marker: str) -> bytes:
    path = HERE / filename
    if path.is_symlink() or not path.is_file():
        raise ValueError('missing ' + filename + ' template')
    text = _decode_lf(path.read_bytes(), filename + ' template')
    if text.count(marker) != 1:
        raise ValueError(filename + ' template marker mismatch')
    if not text.endswith('\n'):
        text += '\n'
    return text.encode('utf-8')


def files(
    *,
    api: bytes | None = None,
    dash: bytes | None = None,
    luci_wireless: bytes | None = None,
    luci_menu: bytes | None = None,
    luci_acl: bytes | None = None,
) -> dict[str, tuple[bytes, int]]:
    outputs: dict[str, tuple[bytes, int]] = {
        HOTSPOT: (_upstream_hotspot_bytes(), 0o644),
        HOTSPOT_BOARD: (_template_bytes(), 0o644),
    }
    if api is not None:
        restored, needs_write = restore_common_api(api)
        if needs_write:
            outputs[COMMON_API] = (restored, 0o644)
    if dash is not None:
        restored, needs_write = restore_e5_dash(dash)
        if needs_write:
            outputs[E5_DASH] = (restored, 0o644)
    luci_inputs = (luci_wireless, luci_menu, luci_acl)
    if any(value is not None for value in luci_inputs):
        if not all(value is not None for value in luci_inputs):
            raise ValueError('LuCI hotspot inputs must be supplied together')
        outputs.update({
            LUCI_WIRELESS: (patch_luci_wireless(luci_wireless), 0o644),
            LUCI_MENU: (patch_luci_menu(luci_menu), 0o644),
            LUCI_ACL: (patch_luci_acl(luci_acl), 0o644),
            HOTSPOT_RPC: (_optional_template('hotspot-rpc.uc', RPC_MARKER), 0o644),
            RPCD_HOTSPOT: (_optional_template('nxhotspot', RPC_MARKER), 0o755),
            LUCI_VIEW: (_optional_template('nx-hotspot.js', LUCI_VIEW_MARKER), 0o644),
            LUCI_MENU_APP: (_optional_template(
                'luci-app-nx-hotspot.json', 'admin/network/nx-hotspot'), 0o644),
        })
    return outputs


def _relative(name: str) -> PurePosixPath:
    relative = PurePosixPath(name)
    if not relative.parts or relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Unsafe offline-root path: ' + name)
    return relative


def _inside(root: Path, name: str) -> Path:
    relative = _relative(name)
    path = root.joinpath(*relative.parts)
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise ValueError('Path escapes offline root: ' + relative.as_posix())
    return path


def _check_components(root: Path, name: str, *, output: bool) -> Path:
    relative = _relative(name)
    path = _inside(root, name)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing symlink in offline-root path: ' + name)
        if current.exists() and not current.is_dir():
            raise ValueError('Offline-root path is not a directory: ' + name)
    if path.is_symlink():
        raise ValueError('Refusing to replace symlink at ' + name)
    if output and path.exists() and not path.is_file():
        raise ValueError('Refusing to replace non-file at ' + name)
    return path


def _check_root(root: Path) -> Path:
    candidate = Path(root)
    if not candidate.is_dir():
        raise ValueError('target root is not a directory')
    resolved = candidate.resolve()
    if resolved == Path(resolved.anchor):
        raise ValueError('Refusing to stage the host filesystem root; use an offline root')
    marker = _check_components(resolved, PROFILE_MARKER, output=False)
    if not marker.is_file():
        raise ValueError('Missing offline NX302J profile: ' + PROFILE_MARKER)
    try:
        profile = marker.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read offline NX302J profile: ' + str(exc)) from exc
    if profile != PROFILE:
        raise ValueError('Offline root profile is ' + (profile or '<empty>') + ', expected ' + PROFILE)
    return resolved


def _optional_input(root: Path, name: str) -> bytes | None:
    path = _check_components(root, name, output=False)
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError('Offline-root input is not a file: ' + name)
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError('Cannot read offline-root input ' + name + ': ' + str(exc)) from exc


def _expected_files(root: Path) -> dict[str, tuple[bytes, int]]:
    template = _template_bytes()
    upstream = _upstream_hotspot_bytes()
    hotspot = _check_components(root, HOTSPOT, output=False)
    if hotspot.exists():
        if not hotspot.is_file():
            raise ValueError('Offline-root input is not a file: ' + HOTSPOT)
        _inspect_hotspot(hotspot.read_bytes(), template, upstream)
    wireless = _optional_input(root, LUCI_WIRELESS)
    if wireless is None:
        return files(
            api=_optional_input(root, COMMON_API),
            dash=_optional_input(root, E5_DASH),
        )
    return files(
        api=_optional_input(root, COMMON_API),
        dash=_optional_input(root, E5_DASH),
        luci_wireless=wireless,
        luci_menu=_optional_input(root, LUCI_MENU),
        luci_acl=_optional_input(root, LUCI_ACL),
    )


def _ensure_parent(root: Path, name: str) -> Path:
    relative = _relative(name)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing symlink in offline-root path: ' + name)
        if current.exists():
            if not current.is_dir():
                raise ValueError('Offline-root path is not a directory: ' + name)
            continue
        current.mkdir()
    return current


def _fsync_directory(path: Path) -> None:
    if os.name == 'nt':
        return
    flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_outputs(root: Path, outputs: dict[str, tuple[bytes, int]]) -> list[str]:
    pending: list[tuple[str, Path, bytes, int, tuple[bytes, int] | None]] = []
    mode_fixes: list[tuple[Path, int]] = []
    for name, (data, mode) in outputs.items():
        path = _check_components(root, name, output=True)
        if path.is_file():
            try:
                current = path.read_bytes()
            except OSError as exc:
                raise ValueError(
                    'Cannot read offline-root file ' + name + ': ' + str(exc)) from exc
            if current == data:
                if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
                    mode_fixes.append((path, mode))
                continue
            original = (current, stat.S_IMODE(path.stat().st_mode))
        else:
            original = None
        pending.append((name, path, data, mode, original))
    if not pending:
        for path, mode in mode_fixes:
            path.chmod(mode)
        return []
    staged: list[tuple[str, Path, str, tuple[bytes, int] | None]] = []
    try:
        for name, path, data, mode, original in pending:
            parent = _ensure_parent(root, name)
            descriptor, temporary = tempfile.mkstemp(
                prefix='.' + path.name + '.', suffix='.hotspot-compat.tmp',
                dir=str(parent))
            opened = False
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    opened = True
                    stream.write(data)
                    stream.flush()
                    os.chmod(temporary, mode)
                    os.fsync(stream.fileno())
            except BaseException:
                if not opened:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                if os.path.exists(temporary):
                    os.unlink(temporary)
                raise
            staged.append((name, path, temporary, original))
        replaced: list[tuple[Path, tuple[bytes, int] | None]] = []
        try:
            for _name, path, temporary, original in staged:
                _replace_file(temporary, path)
                replaced.append((path, original))
            for directory in sorted(
                {path.parent for _name, path, _temporary, _original in staged},
                key=str,
            ):
                _fsync_directory(directory)
        except BaseException:
            for path, original in reversed(replaced):
                try:
                    if original is None:
                        if path.exists():
                            path.unlink()
                    else:
                        raw, original_mode = original
                        descriptor, restore = tempfile.mkstemp(
                            prefix='.' + path.name + '.',
                            suffix='.hotspot-restore.tmp',
                            dir=str(path.parent))
                        try:
                            with os.fdopen(descriptor, 'wb') as stream:
                                stream.write(raw)
                                stream.flush()
                                os.chmod(restore, original_mode)
                                os.fsync(stream.fileno())
                            _replace_file(restore, path)
                            _fsync_directory(path.parent)
                        finally:
                            if os.path.exists(restore):
                                os.unlink(restore)
                except OSError:
                    pass
            raise
        for path, mode in mode_fixes:
            path.chmod(mode)
        return [name for name, _, _, _ in staged]
    finally:
        for _, _, temporary, _ in staged:
            if os.path.exists(temporary):
                os.unlink(temporary)


def stage(root: Path) -> dict[str, object]:
    """Install the hotspot compatibility module and optional runtime fallbacks."""
    root = _check_root(root)
    outputs = _expected_files(root)
    changed = _write_outputs(root, outputs)
    return {
        'root': str(root),
        'files': tuple(outputs),
        'changed': tuple(changed),
    }


def check(root: Path) -> dict[str, object]:
    """Verify managed files without modifying the offline root."""
    root = _check_root(root)
    outputs = _expected_files(root)
    issues = []
    for name, (data, mode) in outputs.items():
        path = _check_components(root, name, output=True)
        if not path.is_file():
            issues.append('missing:' + name)
            continue
        try:
            current = path.read_bytes()
        except OSError as exc:
            issues.append('unreadable:' + name + ':' + str(exc))
            continue
        if current != data:
            issues.append('mismatch:' + name)
        elif os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
            issues.append('mode:' + name)
    return {
        'root': str(root),
        'files': tuple(outputs),
        'issues': tuple(issues),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path,
                        help='existing NX302J OpenWrt offline root')
    parser.add_argument('--check', action='store_true',
                        help='verify managed files without writing')
    args = parser.parse_args(argv)
    try:
        report = check(args.root) if args.check else stage(args.root)
    except (OSError, UnicodeError, ValueError) as exc:
        print('hotspot-compat-stage: ' + str(exc), file=sys.stderr)
        return 2
    if args.check:
        if report['issues']:
            print(
                'NX302J hotspot compatibility check failed: files='
                + str(len(report['files'])) + ' issues='
                + ','.join(report['issues']),
                file=sys.stderr,
            )
            return 2
        print('NX302J hotspot compatibility check passed: files=' + str(len(report['files'])))
        return 0
    print(
        'NX302J hotspot compatibility staged: files=' + str(len(report['files']))
        + ' changed=' + ('yes' if report['changed'] else 'no'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
