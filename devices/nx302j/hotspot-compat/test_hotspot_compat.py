#!/usr/bin/env python3
"""Offline tests for the NX302J standard UCI/netifd hotspot layer."""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
NODE = shutil.which('node')
HARNESS = HERE / 'ucode_harness.cjs'
STANDARD_UCI = HERE / 'hotspot-standard-uci.uc'
E5_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
COMMON_API_UPSTREAM = E5_ROOT / 'devices/common/infoscreen/base/api.uc'
E5_DASH_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'

FAKE_KEY = 'FixtureOnly-9xA!'
FAKE_NEW_KEY = 'FixtureOnly-New7Qz!'


def git_blob(relative: str) -> bytes:
    return subprocess.check_output(
        ['git', '-C', str(E5_ROOT), 'show', 'e12e6b0:' + relative]
    ).replace(b'\r\n', b'\n')


def run_ucode(source: Path | str, scenario: dict):
    if not NODE:
        raise unittest.SkipTest('Node.js is required for ucode logic tests')
    text = source.read_text(encoding='utf8') if isinstance(source, Path) else source
    payload = {'source': text}
    payload.update(scenario)
    proc = subprocess.run(
        [NODE, str(HARNESS)],
        input=json.dumps(payload, ensure_ascii=False).encode('utf8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=False,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr.decode('utf8', errors='replace'))
    reply = json.loads(proc.stdout.decode('utf8'))
    if reply['failure'] is not None:
        raise AssertionError('harness failure: ' + reply['failure'])
    return reply


def uci_state(**changes):
    state = {
        'wireless': {
            'radio0': {
                '.type': 'wifi-device',
                'band': '5g',
                'channel': '36',
                'htmode': 'VHT80',
                'country': 'CN',
                'disabled': '0',
            },
            'default_radio0': {
                '.type': 'wifi-iface',
                'device': 'radio0',
                'mode': 'ap',
                'network': 'lan',
                'ifname': 'wlan0',
                'ssid': 'NX302J-Fixture',
                'encryption': 'psk2+ccmp',
                'key': FAKE_KEY,
                'disabled': '0',
            },
        }
    }
    for section, values in changes.items():
        state['wireless'][section].update(values)
    return state


def scenario(operation, **extra):
    result = {
        'operation': operation,
        'uciState': uci_state(),
        'stat': {'/etc/config/wireless': {'mtime': 100, 'size': 200}},
        'hostapdStatus': {'status': 'ENABLED', 'channel': '36', 'freq': 5180},
        'hostapdClients': {'clients': {
            'AA:BB:CC:DD:EE:01': {'assoc': True, 'signal': -50},
            'AA:BB:CC:DD:EE:02': {'assoc': False, 'signal': -70},
        }},
    }
    result.update(extra)
    return result


class StandardBackendTests(unittest.TestCase):
    def test_upstream_hotspot_is_exact_e12e6b0_23_line_config_set_module(self):
        relative = 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
        upstream = git_blob(relative)
        normalized = E5_UPSTREAM.read_bytes().replace(b'\r\n', b'\n')
        self.assertEqual(normalized, upstream)
        self.assertEqual(len(upstream.splitlines()), 23)
        self.assertEqual(
            re.findall(rb'^export function ([A-Za-z0-9_]+)', upstream, re.M),
            [b'config', b'set'],
        )
        self.assertEqual(
            hashlib.sha256(upstream).hexdigest(),
            '8db507751e195a72d3b9fadcba795e925832c15df78e900457e551cdd60d2edf',
        )

    def test_upstream_api_and_dash_keep_e12e6b0_bytes_except_bluetooth_timeout(self):
        self.assertEqual(
            E5_DASH_UPSTREAM.read_bytes().replace(b'\r\n', b'\n'),
            git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'),
        )
        api = COMMON_API_UPSTREAM.read_text('utf8')
        upstream = git_blob(
            'devices/common/infoscreen/base/api.uc'
        ).decode('utf8')
        changed = [
            line for line in difflib.unified_diff(
                upstream.splitlines(), api.splitlines(),
                fromfile='e12e6b0', tofile='worktree', lineterm='', n=0,
            )
            if line.startswith(('+', '-'))
            and not line.startswith(('+++', '---'))
        ]
        self.assertEqual(len(changed), 2, changed)
        self.assertIn(
            "system('(bluetoothctl --timeout 20 scan on", changed[0]
        )
        self.assertIn("system('(timeout 20 bluetoothctl scan on", changed[1])
        dash = E5_DASH_UPSTREAM.read_text('utf8')
        self.assertNotIn('NX302J_STANDARD_UCI_HOTSPOT_V1', api)
        self.assertNotIn('NX302J_STANDARD_UCI_HOTSPOT_V1', dash)
        self.assertNotIn('hotspot.runtime()', api)
        self.assertNotIn('radio=hotspot.runtime()', dash)

    def test_board_uci_module_keeps_nx_extensions_off_upstream_path(self):
        source = STANDARD_UCI.read_text(encoding='utf8')
        self.assertIn('NX302J standard UCI/netifd hotspot backend.', source)
        self.assertIn(
            '// Board-only extensions installed as /usr/libexec/nx302j/hotspot-uci.uc.',
            source,
        )
        for name in (
            'snapshot', 'update', 'ufi_fields', 'ufi_action',
            'runtime', 'status', 'sleep_status', 'sleep_set',
        ):
            with self.subTest(name=name):
                self.assertIn('export function ' + name + '(', source)
        for contract in ('uci_mod', 'network.wireless', 'wifi reload', 'radio0', 'default_radio0'):
            self.assertIn(contract, source)
        self.assertFalse((HERE / 'hotspot.uc').exists())
        self.assertFalse((HERE / 'hotspot-bridge.uc').exists())
        self.assertFalse((HERE / 'nx_hotspot.py').exists())
        self.assertFalse((HERE / 'hotspot-rpc.uc').exists())
        self.assertFalse((HERE / 'nxhotspot').exists())
        self.assertFalse((HERE / 'nx-hotspot.js').exists())
        self.assertFalse((HERE / 'luci-app-nx-hotspot.json').exists())

    def test_snapshot_projects_existing_wireless_values_without_secret(self):
        reply = run_ucode(STANDARD_UCI, scenario({'name': 'snapshot'}))
        result = reply['result']
        self.assertTrue(result['available'])
        self.assertTrue(result['configured'])
        self.assertTrue(result['enabled'])
        self.assertTrue(result['up'])
        self.assertEqual(result['iface'], 'default_radio0')
        self.assertEqual(result['radio'], 'radio0')
        self.assertEqual(result['device'], 'wlan0')
        self.assertEqual(result['section'], 'default_radio0')
        self.assertEqual(result['ifname'], 'wlan0')
        self.assertEqual(result['owner'], 'hostapd.wlan0')
        self.assertEqual(result['manager'], 'netifd')
        self.assertEqual(result['ssid'], 'NX302J-Fixture')
        self.assertTrue(result['secured'])
        self.assertEqual(result['encryption'], 'psk2+ccmp')
        self.assertEqual(result['channel'], '36')
        self.assertEqual(result['band'], '5g')
        self.assertEqual(result['htmode'], 'VHT80')
        self.assertEqual(result['country'], 'CN')
        self.assertEqual(result['freq'], 5180)
        self.assertEqual(result['qr_revision'], '100:200')
        self.assertEqual(result['clients'], [{'mac': 'aa:bb:cc:dd:ee:01', 'via': 'wifi'}])
        self.assertTrue(result['clients_known'])
        self.assertNotIn(FAKE_KEY, json.dumps(result))

    def test_config_and_status_follow_uci_and_network_wireless(self):
        config = run_ucode(STANDARD_UCI, scenario({'name': 'config'}))['result']
        self.assertTrue(config['available'])
        self.assertEqual(config['key'], FAKE_KEY)
        self.assertEqual(config['encryption'], 'psk2+ccmp')
        self.assertEqual(config['channel'], '36')
        self.assertEqual(config['band'], '5g')

        status = run_ucode(STANDARD_UCI, scenario({'name': 'status'}))['result']
        self.assertTrue(status['available'])
        self.assertTrue(status['up'])
        self.assertEqual(status['section'], 'default_radio0')
        self.assertEqual(status['radio'], 'radio0')
        self.assertEqual(status['device'], 'wlan0')
        self.assertEqual(status['ssid'], 'NX302J-Fixture')
        self.assertEqual(status['enc'], 'psk2+ccmp')
        self.assertEqual(status['hidden'], 0)
        self.assertEqual(status['htmode'], 'VHT80')
        self.assertEqual(status['country'], 'CN')
        self.assertTrue(status['clients_known'])

    def test_standard_runtime_reads_network_wireless(self):
        reply = run_ucode(STANDARD_UCI, scenario({'name': 'runtime'}))
        self.assertEqual(reply['result'], {
            'radio0': {'up': True, 'pending': False,
                       'interfaces': [{'section': 'default_radio0', 'ifname': 'wlan0'}]},
        })
        self.assertIn(['network.wireless', 'status'], reply['ubus']['calls'])

    def test_ufi_fields_use_standard_uci_state(self):
        reply = run_ucode(STANDARD_UCI, scenario({'name': 'ufi_fields'}))
        fields = reply['result']
        self.assertEqual(fields['WiFiModuleSwitch'], '1')
        item = fields['ResponseList'][0]
        self.assertEqual(item['AccessPointSwitchStatus'], '1')
        self.assertEqual(item['AccessPointIndex'], 0)
        self.assertEqual(item['ChipIndex'], '1')
        self.assertEqual(item['SSID'], 'NX302J-Fixture')
        self.assertEqual(item['Password'], base64.b64encode(FAKE_KEY.encode()).decode())
        self.assertEqual(item['AuthMode'], 'WPA2PSK')
        self.assertEqual(item['ApMaxStationNumber'], '8')
        self.assertEqual(item['ApBroadcastDisabled'], '0')
        self.assertEqual(item['ApIsolate'], '0')
        self.assertEqual(item['QrImageUrl'], '/linux/placeholder.svg')
        self.assertNotIn(FAKE_KEY, json.dumps(fields))

    def test_set_updates_disabled_flags_and_preserves_other_uci_values(self):
        reply = run_ucode(STANDARD_UCI, scenario({'name': 'set', 'on': False}))
        self.assertEqual(reply['result'], {'ok': True, 'op': 'wifi off'})
        self.assertEqual(reply['uciState']['wireless']['radio0']['disabled'], '1')
        self.assertEqual(reply['uciState']['wireless']['default_radio0']['disabled'], '1')
        self.assertEqual(reply['uciState']['wireless']['radio0']['channel'], '36')
        self.assertEqual(reply['uciState']['wireless']['radio0']['htmode'], 'VHT80')
        self.assertEqual(reply['uciState']['wireless']['radio0']['country'], 'CN')
        self.assertEqual(reply['uciState']['wireless']['default_radio0']['ssid'], 'NX302J-Fixture')
        self.assertEqual(reply['uciState']['wireless']['default_radio0']['key'], FAKE_KEY)
        self.assertIn('wifi reload', reply['systemCalls'][0])
        self.assertIn({'op': 'commit', 'key': 'wireless'}, reply['uciCalls'])

    def test_set_reports_commit_and_reload_failures(self):
        commit = run_ucode(STANDARD_UCI, scenario({'name': 'set', 'on': True},
                                                  uciCommitFails=True))
        self.assertEqual(commit['result'], {'ok': False, 'error': 'Cannot save hotspot setting'})
        self.assertEqual(commit['systemCalls'], [])

        reload = run_ucode(STANDARD_UCI, scenario({'name': 'set', 'on': True}, systemRc=1))
        self.assertEqual(reload['result'], {'ok': False, 'error': '热点重载失败'})

    def test_update_changes_only_requested_fields(self):
        ssid = run_ucode(STANDARD_UCI, scenario({'name': 'update'}, changes={'ssid': 'Renamed'}))
        self.assertEqual(ssid['result'], {'ok': True, 'applied': ['ssid']})
        self.assertEqual(ssid['uciState']['wireless']['default_radio0']['ssid'], 'Renamed')
        self.assertEqual(ssid['uciState']['wireless']['default_radio0']['key'], FAKE_KEY)

        key = run_ucode(STANDARD_UCI, scenario({'name': 'update'}, changes={'password': FAKE_NEW_KEY}))
        self.assertEqual(key['result'], {'ok': True, 'applied': ['key']})
        self.assertEqual(key['uciState']['wireless']['default_radio0']['key'], FAKE_NEW_KEY)
        self.assertEqual(key['uciState']['wireless']['default_radio0']['ssid'], 'NX302J-Fixture')
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(key['result']))

        noop = run_ucode(STANDARD_UCI, scenario({'name': 'update'}, changes={'ssid': 'NX302J-Fixture'}))
        self.assertEqual(noop['result'], {'ok': True, 'applied': [], 'unchanged': True})
        self.assertEqual(noop['systemCalls'], [])

    def test_update_validates_fields_and_password_shape(self):
        for changes, error in (
            ({'ssid': 'x' * 33}, '热点名称无效'),
            ({'ssid': ' bad'}, '热点名称无效'),
            ({'password': 'short'}, '热点密码格式无效'),
            ({'extra': 1}, '包含不支持的热点字段'),
        ):
            with self.subTest(changes=changes):
                reply = run_ucode(STANDARD_UCI, scenario({'name': 'update'}, changes=changes))
                self.assertEqual(reply['result'], {'ok': False, 'error': error})
                self.assertEqual(reply['systemCalls'], [])

    def test_ufi_action_switch_and_set_access_point(self):
        on = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={'action': 'switchWiFiModule', 'SwitchOption': 1},
        ))
        self.assertEqual(on['result'], {'ok': True, 'result': 'success'})
        self.assertEqual(on['uciState']['wireless']['radio0']['disabled'], '0')
        self.assertEqual(on['uciState']['wireless']['default_radio0']['disabled'], '0')

        chip = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={'action': 'switchWiFiChip', 'ChipEnum': 'chip2'},
        ))
        self.assertEqual(chip['result'], {'ok': True, 'result': 'success'})

        wrong_chip = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={'action': 'switchWiFiChip', 'ChipEnum': 'chip1'},
        ))
        self.assertEqual(wrong_chip['result'], {'ok': False, 'error': '无线频段切换不受支持'})
        self.assertEqual(wrong_chip['systemCalls'], [])

        form = {
            'action': 'setAccessPointInfo',
            'SSID': 'Renamed-AP',
            'AuthMode': 'WPA2PSK',
            'EncrypType': 'CCMP',
            'Password': base64.b64encode(FAKE_NEW_KEY.encode()).decode(),
            'ApMaxStationNumber': 8,
            'ApBroadcastDisabled': 0,
            'ApIsolate': 0,
            'ChipIndex': 1,
            'AccessPointIndex': 0,
        }
        updated = run_ucode(STANDARD_UCI, scenario({'name': 'ufi_action'}, form=form))
        self.assertEqual(updated['result'], {
            'ok': True, 'result': 'success', 'applied': ['ssid', 'key'],
        })
        self.assertEqual(updated['uciState']['wireless']['default_radio0']['ssid'], 'Renamed-AP')
        self.assertEqual(updated['uciState']['wireless']['default_radio0']['key'], FAKE_NEW_KEY)
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(updated['result']))

    def test_ufi_set_access_point_applies_security_hidden_and_client_options(self):
        form = {
            'action': 'setAccessPointInfo',
            'SSID': 'NX302J-Fixture',
            'AuthMode': 'WPA2PSK',
            'EncrypType': 'CCMP',
            'Password': base64.b64encode(FAKE_KEY.encode()).decode(),
            'ApMaxStationNumber': 12,
            'ApBroadcastDisabled': 1,
            'ApIsolate': 1,
            'ChipIndex': 1,
            'AccessPointIndex': 0,
        }
        updated = run_ucode(STANDARD_UCI, scenario({'name': 'ufi_action'}, form=form))
        self.assertEqual(updated['result'], {
            'ok': True,
            'result': 'success',
            'applied': ['hidden', 'maxassoc', 'isolate'],
        })
        iface = updated['uciState']['wireless']['default_radio0']
        self.assertEqual(iface['maxassoc'], '12')
        self.assertEqual(iface['hidden'], '1')
        self.assertEqual(iface['isolate'], '1')
        self.assertEqual(iface['encryption'], 'psk2+ccmp')
        self.assertEqual(iface['key'], FAKE_KEY)

        opened = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={
                'action': 'setAccessPointInfo',
                'SSID': 'NX302J-Fixture',
                'AuthMode': 'OPEN',
                'EncrypType': 'NONE',
                'ApMaxStationNumber': 8,
                'ApBroadcastDisabled': 0,
                'ApIsolate': 0,
                'ChipIndex': 1,
                'AccessPointIndex': 0,
            },
        ))
        self.assertEqual(opened['result'], {
            'ok': True, 'result': 'success', 'applied': ['encryption', 'key'],
        })
        self.assertEqual(
            opened['uciState']['wireless']['default_radio0']['encryption'], 'none')
        self.assertEqual(
            opened['uciState']['wireless']['default_radio0']['key'], '')

        sec = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={
                'action': 'setAccessPointInfo',
                'SSID': 'NX302J-Fixture',
                'AuthMode': 'WPA2PSKWPA3PSK',
                'EncrypType': 'CCMP',
                'Password': base64.b64encode(FAKE_NEW_KEY.encode()).decode(),
                'ApMaxStationNumber': 8,
                'ApBroadcastDisabled': 0,
                'ApIsolate': 0,
                'ChipIndex': 1,
                'AccessPointIndex': 0,
            },
        ))
        self.assertEqual(sec['result'], {
            'ok': True,
            'result': 'success',
            'applied': ['encryption', 'key'],
        })
        self.assertEqual(
            sec['uciState']['wireless']['default_radio0']['encryption'], 'sae-mixed')
        self.assertEqual(
            sec['uciState']['wireless']['default_radio0']['key'], FAKE_NEW_KEY)

    def test_ufi_fields_and_update_follow_optional_hostapd_settings(self):
        state = uci_state(default_radio0={
            'encryption': 'sae-mixed',
            'hidden': '1',
            'maxassoc': '12',
            'isolate': '1',
        })
        fields = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_fields'},
            uciState=state,
        ))['result']['ResponseList'][0]
        self.assertEqual(fields['AuthMode'], 'WPA2PSKWPA3PSK')
        self.assertEqual(fields['ApMaxStationNumber'], '12')
        self.assertEqual(fields['ApBroadcastDisabled'], '1')
        self.assertEqual(fields['ApIsolate'], '1')

        invalid = run_ucode(STANDARD_UCI, scenario(
            {'name': 'ufi_action'},
            form={'action': 'setAccessPointInfo', 'ApMaxStationNumber': 65},
        ))
        self.assertEqual(invalid['result'], {'ok': False, 'error': '最大客户端数无效'})
        self.assertEqual(invalid['systemCalls'], [])

    def test_repeated_calls_reuse_one_ubus_connection_and_release_on_error(self):
        reply = run_ucode(STANDARD_UCI, scenario({'name': 'snapshot'}))
        self.assertEqual(reply['ubus']['connects'], 1)
        self.assertEqual(reply['ubus']['disconnects'], 0)
        self.assertEqual(reply['ubus']['live'], 1)

        failed = run_ucode(STANDARD_UCI, scenario({'name': 'snapshot'}, failBusCalls=True))
        self.assertFalse(failed['result']['up'])
        self.assertTrue(failed['result']['available'])
        self.assertGreaterEqual(failed['ubus']['connects'], 2)
        self.assertEqual(failed['ubus']['connects'], failed['ubus']['disconnects'])
        self.assertEqual(failed['ubus']['live'], 0)

    def test_standard_backend_has_no_private_owner_or_legacy_config_paths(self):
        source = STANDARD_UCI.read_text(encoding='utf8')
        for forbidden in (
            '/opt/nx-e5/nx-hotspot.uc',
            '/run/mu300-hostapd.conf',
            '/etc/mu300/hotspot.conf',
            'mu300-charge',
        ):
            self.assertNotIn(forbidden, source)
        self.assertIn('function bus_release()', source)
        self.assertIn('disconnect()', source)

    def test_kano_status_matches_panel_hotspot_contract(self):
        reply = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_status'},
            fsFiles={'/sys/class/net/wlan0/address': 'AA:BB:CC:DD:EE:10\n'},
        ))
        result = reply['result']
        self.assertTrue(result['available'])
        status = result['status']
        self.assertEqual(status['state'], 'enabled')
        self.assertIs(status['enabled'], True)
        self.assertEqual(status['ssid'], 'NX302J-Fixture')
        self.assertEqual(status['passphrase'], FAKE_KEY)
        self.assertEqual(status['security'], 'wpa2')
        self.assertEqual(status['bands'], ['5'])
        self.assertEqual(status['channels'], ['36'])
        self.assertEqual(status['max_bandwidth'], '80')
        self.assertEqual(status['runtime_channel'], '36')
        self.assertEqual(status['runtime_frequency_mhz'], 5180)
        self.assertEqual(status['max_clients'], 8)
        self.assertIs(status['hidden'], False)
        self.assertEqual(status['bssid'], 'AA:BB:CC:DD:EE:10')
        self.assertIs(status['wifi6'], False)
        self.assertIs(status['wifi7'], False)
        self.assertEqual(status['country'], 'CN')
        self.assertEqual(result['capabilities'], {
            'band_2g': True,
            'band_5g': True,
            'band_6g': False,
            'band_60g': False,
        })

    def test_standard_netifd_interface_drives_owner_and_bssid(self):
        runtime = {
            'radio0': {
                'up': True,
                'pending': False,
                'interfaces': [
                    {'section': 'default_radio0', 'ifname': 'phy0-ap0'},
                ],
            },
        }
        state = uci_state(default_radio0={'ifname': ''})
        snapshot = run_ucode(STANDARD_UCI, scenario(
            {'name': 'snapshot'},
            uciState=state,
            runtime=runtime,
            ubusList=['hostapd.phy0-ap0'],
        ))['result']
        self.assertEqual(snapshot['device'], 'phy0-ap0')
        self.assertEqual(snapshot['ifname'], 'phy0-ap0')
        self.assertEqual(snapshot['owner'], 'hostapd.phy0-ap0')

        status = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_status'},
            uciState=state,
            runtime=runtime,
            ubusList=['hostapd.phy0-ap0'],
            fsFiles={'/sys/class/net/phy0-ap0/address': '40:45:DA:78:A0:2B\n'},
        ))['result']
        self.assertTrue(status['available'])
        self.assertEqual(status['status']['bssid'], '40:45:DA:78:A0:2B')

    def test_kano_configure_maps_panel_fields_and_schedules_reload(self):
        changes = {
            'ssid': 'KANO-Renamed',
            'security': 'wpa2',
            'passphrase': FAKE_NEW_KEY,
            'hidden': True,
            'max_clients': 12,
            'band': '2',
            'channel': '11',
            'max_bandwidth': '40',
            'country': 'US',
            'restart': True,
        }
        reply = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_configure'},
            changes=changes,
        ))
        result = reply['result']
        self.assertTrue(result['ok'])
        self.assertTrue(result['restart'])
        self.assertEqual(result['country'], 'us')
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(result))
        iface = reply['uciState']['wireless']['default_radio0']
        radio = reply['uciState']['wireless']['radio0']
        self.assertEqual(iface['ssid'], 'KANO-Renamed')
        self.assertEqual(iface['encryption'], 'psk2')
        self.assertEqual(iface['key'], FAKE_NEW_KEY)
        self.assertEqual(iface['hidden'], '1')
        self.assertEqual(iface['maxassoc'], '12')
        self.assertEqual(radio['band'], '2g')
        self.assertEqual(radio['channel'], '11')
        self.assertEqual(radio['htmode'], 'VHT40')
        self.assertEqual(radio['country'], 'US')
        self.assertEqual(len(reply['systemCalls']), 1)
        self.assertIn('network reload', reply['systemCalls'][0])
        self.assertIn('wifi reload', reply['systemCalls'][0])

    def test_kano_configure_rejects_invalid_values_before_writing(self):
        cases = (
            ({'security': 'wep'}, '不支持的 security 模式'),
            ({'security': 'wpa2', 'passphrase': 'short'}, 'Wi-Fi 密码长度需为 8~63 字符'),
            ({'max_clients': 129}, 'max_clients 范围 1~128'),
            ({'channel': 'bad'}, '热点信道无效'),
            ({'band': '6'}, '热点频段无效'),
            ({'country': 'USA'}, '国家码无效'),
            ({'unknown': 1}, '包含不支持的热点字段'),
        )
        for changes, error in cases:
            with self.subTest(changes=changes):
                reply = run_ucode(STANDARD_UCI, scenario(
                    {'name': 'kano_configure'},
                    changes=changes,
                ))
                self.assertEqual(reply['result'], {'ok': False, 'error': error})
                self.assertEqual(reply['systemCalls'], [])
                self.assertFalse(any(
                    call.get('op') in ('set', 'commit', 'delete')
                    for call in reply['uciCalls']
                ))

    def test_kano_configure_restores_uci_when_reload_launch_fails(self):
        reply = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_configure'},
            changes={'ssid': 'Should-Rollback'},
            systemRc=1,
        ))
        self.assertEqual(reply['result'], {'ok': False, 'error': '热点重载失败'})
        self.assertEqual(
            reply['uciState']['wireless']['default_radio0']['ssid'],
            'NX302J-Fixture',
        )
        self.assertEqual(
            [call for call in reply['uciCalls'] if call.get('op') == 'commit']
            .__len__(),
            2,
        )

    def test_kano_set_updates_disabled_flags_with_async_reload(self):
        reply = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_set'},
            on=False,
        ))
        self.assertEqual(reply['result'], {
            'ok': True,
            'state': 'disabled',
            'enabled': False,
        })
        self.assertEqual(reply['uciState']['wireless']['radio0']['disabled'], '1')
        self.assertEqual(
            reply['uciState']['wireless']['default_radio0']['disabled'], '1')
        self.assertEqual(len(reply['systemCalls']), 1)
        self.assertIn('sleep 1', reply['systemCalls'][0])

        failed = run_ucode(STANDARD_UCI, scenario(
            {'name': 'kano_set'},
            on=True,
            uciCommitFails=True,
        ))
        self.assertEqual(failed['result'], {
            'ok': False,
            'error': 'Cannot save hotspot setting',
        })
        self.assertEqual(failed['systemCalls'], [])

    def test_upstream_e5_requires_a_uci_ap_and_reports_exact_errors(self):
        empty = run_ucode(E5_UPSTREAM, {
            'operation': {'name': 'config'},
            'uciForeach': {'wireless.wifi-iface': []},
        })
        self.assertEqual(empty['result'], {'available': False, 'enabled': False})
        self.assertEqual(empty['runCalls'], [])


if __name__ == '__main__':
    unittest.main()
