#!/usr/bin/env python3
"""Offline tests for the NX302J standard UCI/netifd hotspot layer."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import shutil
import subprocess
import unittest


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
NODE = shutil.which('node')
HARNESS = HERE / 'ucode_harness.cjs'
RPC = HERE / 'hotspot-rpc.uc'
STANDARD_UCI = HERE / 'hotspot-standard-uci.uc'
LEGACY_COMPAT = HERE / 'hotspot.uc'
NX_OWNER = WORKSPACE / 'tools/nx-display/nx-hotspot.uc'
E5_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'

FAKE_KEY = 'FixtureOnly-9xA!'
FAKE_NEW_KEY = 'FixtureOnly-New7Qz!'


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
    def test_standard_uci_backend_is_staged_and_legacy_template_is_thin(self):
        source = STANDARD_UCI.read_text(encoding='utf8')
        self.assertIn('NX302J standard UCI/netifd hotspot backend.', source)
        for contract in ('uci_mod', 'network.wireless', 'wifi reload', 'radio0', 'default_radio0'):
            self.assertIn(contract, source)
        legacy = LEGACY_COMPAT.read_text(encoding='utf8')
        self.assertIn('DEPRECATED legacy standalone-hostapd compatibility template', legacy)
        self.assertNotIn('loadfile', legacy)
        self.assertNotIn('NX_MODULE', legacy)
        self.assertLess(len(legacy), 4000)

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

    def test_legacy_template_is_deprecated_and_fail_closed(self):
        reply = run_ucode(LEGACY_COMPAT, scenario({'name': 'snapshot'}))
        self.assertFalse(reply['result']['available'])
        self.assertIn('DEPRECATED', reply['result']['error'])
        fields = run_ucode(LEGACY_COMPAT, scenario({'name': 'ufi_fields'}))['result']
        self.assertEqual(fields, {'WiFiModuleSwitch': '0', 'ResponseList': []})

    def test_local_rpc_adapter_uses_standard_backend(self):
        listed = run_ucode(RPC, {'rpc': True, 'argv': ['list']})['result']
        self.assertEqual(listed, {
            'status': {},
            'set': {'enabled': False},
            'update': {'ssid': 'String', 'password': 'String'},
        })
        status = run_ucode(RPC, {
            'rpc': True,
            'argv': ['call', 'status'],
            'snapshotResult': {'available': True, 'ssid': 'NX302J-Fixture'},
        })['result']
        self.assertTrue(status['available'])
        updated = run_ucode(RPC, {
            'rpc': True,
            'argv': ['call', 'update'],
            'stdin': json.dumps({'ssid': 'Renamed'}),
            'hotspotUpdateResult': {'ok': True, 'applied': ['ssid']},
        })['result']
        self.assertEqual(updated, {'ok': True, 'applied': ['ssid']})

    def test_legacy_owner_no_longer_owns_wifi_sleep(self):
        source = NX_OWNER.read_text(encoding='utf8')
        self.assertIn('DEPRECATED legacy NX302J standalone hostapd', source)
        self.assertIn("method == 'GET' && path == '/snapshot'", source)
        self.assertNotIn("method == 'TICK' && path == '/sleep'", source)
        self.assertNotIn("path == '/settings/wifi_sleep'", source)
        self.assertNotIn('OWNER_FILE', source)
        self.assertIn('function bus_release()', source)
        self.assertIn('disconnect()', source)

    def test_upstream_e5_requires_a_uci_ap_and_reports_exact_errors(self):
        empty = run_ucode(E5_UPSTREAM, {
            'operation': {'name': 'config'},
            'uciForeach': {'wireless.wifi-iface': []},
        })
        self.assertEqual(empty['result'], {'available': False, 'enabled': False})
        self.assertEqual(empty['runCalls'], [])


if __name__ == '__main__':
    unittest.main()
