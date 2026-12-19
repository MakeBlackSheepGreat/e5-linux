#!/usr/bin/env python3
"""Offline tests for the NX302J standalone-hostapd hotspot compatibility layer."""
from __future__ import annotations

import base64
import hashlib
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
FIXTURES = HERE / 'fixtures'
RPC = HERE / 'hotspot-rpc.uc'

E5_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
MU300_UPSTREAM = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/hotspot.uc'
)
COMPAT = HERE / 'hotspot.uc'
NX_OWNER = WORKSPACE / 'tools/nx-display/nx-hotspot.uc'
NX_OWNER_SHA256 = '8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80'

FAKE_KEY = 'FixtureOnly-9xA!'
FAKE_NEW_KEY = 'FixtureOnly-New7Qz!'


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def fake_wifi(**changes):
    result = {
        'ssid': 'NX302J-Fixture',
        'secured': True,
        'hidden': False,
        'up': True,
        'channel': '36',
        'band': '5G',
        'freq': 5180,
        'qr_revision': 'rev-fixture',
        'error': None,
    }
    result.update(changes)
    return result


def nx_responses(wifi=None, *, key=FAKE_KEY, key_available=True, **extra):
    responses = {
        'GET /snapshot': {
            'known': True,
            'wifi': fake_wifi() if wifi is None else wifi,
            'clients': [],
        },
        'GET /wifi-key': {
            'available': key_available,
            'key': key if key_available else None,
        },
    }
    responses.update(extra)
    return responses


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


def ufi_form(**changes):
    form = {
        'action': 'setAccessPointInfo',
        'SSID': 'NX302J-Fixture-Renamed',
        'AuthMode': 'WPA2PSK',
        'EncrypType': 'CCMP',
        'Password': base64.b64encode(FAKE_NEW_KEY.encode('ascii')).decode('ascii'),
        'ApMaxStationNumber': 8,
        'ApBroadcastDisabled': 0,
        'ApIsolate': 0,
        'ChipIndex': 1,
        'AccessPointIndex': 0,
    }
    form.update(changes)
    return form


class UpstreamBaseline(unittest.TestCase):
    def test_nx_owner_exposes_the_probed_read_and_write_routes(self):
        raw = NX_OWNER.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), NX_OWNER_SHA256)
        source = raw.decode('utf8')
        for contract in (
            "method == 'GET' && path == '/snapshot'",
            "method == 'GET' && path == '/wifi-key'",
            "method == 'POST' && path == '/wifi'",
            "method == 'GET' && path == '/settings/hotspot'",
            "method == 'POST' && path == '/settings/hotspot'",
            'ssid,',
            'channel,',
            'freq:',
            'band,',
            'secured:cfg.secured',
            'hidden:cfg.hidden',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, source)

    def test_upstream_e5_requires_a_uci_ap_and_reports_exact_errors(self):
        empty = run_ucode(E5_UPSTREAM, {
            'operation': {'name': 'config'},
            'uciForeach': {'wireless.wifi-iface': []},
        })
        self.assertEqual(empty['result'], {'available': False, 'enabled': False})
        self.assertEqual(empty['runCalls'], [])

        setter = run_ucode(E5_UPSTREAM, {
            'operation': {'name': 'set', 'on': True},
            'contract': 'e5',
            'uciForeach': {'wireless.wifi-iface': []},
        })
        self.assertEqual(setter['result'], {'ok': False, 'error': 'No hotspot configured'})
        self.assertEqual(setter['runCalls'], [])

        present = run_ucode(E5_UPSTREAM, {
            'operation': {'name': 'config'},
            'uciForeach': {'wireless.wifi-iface': [{
                '.name': 'ap0',
                'mode': 'ap',
                'device': 'radio0',
                'ssid': 'UCI-AP',
                'encryption': 'psk2',
                'disabled': '0',
            }]},
            'uciValues': {'wireless.radio0.disabled': '0'},
            'stat': {'/etc/config/wireless': {'mtime': 7}},
        })
        self.assertTrue(present['result']['available'])
        self.assertEqual(present['result']['iface'], 'ap0')
        self.assertEqual(present['result']['radio'], 'radio0')
        self.assertTrue(present['result']['enabled'])

    def test_upstream_mu300_status_requires_a_uci_ap(self):
        result = run_ucode(MU300_UPSTREAM, {
            'operation': {'name': 'status'},
            'uciForeach': {'wireless.wifi-iface': []},
            'runtime': None,
            'device': 'wlan0',
        })
        self.assertEqual(result['result'], {
            'available': False,
            'up': False,
            'error': '没有配置热点',
        })


class NxHotspotContracts(unittest.TestCase):
    def test_e5_config_reads_standalone_hostapd_without_uci(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'config'},
            'nxResponses': nx_responses(),
        })
        result = run['result']
        self.assertTrue(result['available'])
        self.assertEqual(result['iface'], 'wlan0')
        self.assertEqual(result['radio'], 'wlan0')
        self.assertEqual(result['device'], 'wlan0')
        self.assertEqual(result['ssid'], 'NX302J-Fixture')
        self.assertEqual(result['key'], FAKE_KEY)
        self.assertEqual(result['encryption'], 'psk2')
        self.assertTrue(result['secured'])
        self.assertFalse(result['hidden'])
        self.assertTrue(result['enabled'])
        self.assertEqual(result['channel'], '36')
        self.assertEqual(result['band'], '5G')
        self.assertEqual(run['loadCalls'], [['/opt/nx-e5/nx-hotspot.uc', {'raw_mode': True}]])
        self.assertEqual([(c['method'], c['path']) for c in run['nxCalls']], [
            ('GET', '/snapshot'), ('GET', '/wifi-key')])
        self.assertEqual(run['uciCalls'], [])
        self.assertEqual(run['systemCalls'], [])
        self.assertEqual(run['runCalls'], [])

    def test_e5_and_mu300_setters_only_call_nx_owner(self):
        e5 = run_ucode(COMPAT, {
            'operation': {'name': 'set', 'on': True},
            'contract': 'e5',
            'nxResponses': nx_responses(**{
                'POST /wifi': {'ok': True, 'item': {'id': 'enabled', 'value': True}},
            }),
        })
        self.assertEqual(e5['result'], {'ok': True, 'op': 'wifi on'})
        self.assertIn({'method': 'POST', 'path': '/wifi', 'body': {'on': True}}, e5['nxCalls'])
        self.assertEqual(e5['uciCalls'], [])
        self.assertEqual(e5['systemCalls'], [])
        self.assertEqual(e5['runCalls'], [])

        mu300 = run_ucode(COMPAT, {
            'operation': {'name': 'set', 'on': False},
            'contract': 'mu300',
            'runtime': {},
            'selected': None,
            'device': 'wlan0',
            'nxResponses': nx_responses(**{
                'POST /wifi': {'ok': True, 'item': {'id': 'enabled', 'value': False}},
            }),
        })
        self.assertEqual(mu300['result'], {'ok': True, 'op': 'wifi off'})
        self.assertIn({'method': 'POST', 'path': '/wifi', 'body': {'on': False}}, mu300['nxCalls'])
        self.assertEqual(mu300['uciCalls'], [])
        self.assertEqual(mu300['systemCalls'], [])

    def test_mu300_setter_rejects_mismatched_selected_or_device(self):
        for selected, device, expected in (
            ('other', 'wlan0', '热点配置节不存在或不是 AP'),
            (None, 'wlan1', '热点设备不存在'),
        ):
            with self.subTest(selected=selected, device=device):
                run = run_ucode(COMPAT, {
                    'operation': {'name': 'set', 'on': True},
                    'contract': 'mu300',
                    'runtime': {},
                    'selected': selected,
                    'device': device,
                    'nxResponses': nx_responses(**{'POST /wifi': {'ok': True}}),
                })
                self.assertEqual(run['result'], {'ok': False, 'error': expected})
                self.assertEqual(run['nxCalls'], [])

    def test_mu300_status_uses_snapshot_when_network_wireless_is_absent(self):
        result = run_ucode(COMPAT, {
            'operation': {'name': 'status'},
            'runtime': None,
            'device': 'wlan0',
            'nxResponses': nx_responses(fake_wifi(hidden=True, band='5G')),
        })['result']
        self.assertTrue(result['available'])
        self.assertEqual(result['section'], 'wlan0')
        self.assertEqual(result['radio'], 'wlan0')
        self.assertEqual(result['device'], 'wlan0')
        self.assertTrue(result['enabled'])
        self.assertTrue(result['up'])
        self.assertFalse(result['pending'])
        self.assertEqual(result['ssid'], 'NX302J-Fixture')
        self.assertEqual(result['enc'], 'psk2')
        self.assertEqual(result['hidden'], 1)
        self.assertEqual(result['channel'], '36')
        self.assertEqual(result['band'], '5G')

    def test_configured_but_stopped_hotspot_remains_available(self):
        off = nx_responses(fake_wifi(up=False, error=None))
        config = run_ucode(COMPAT, {
            'operation': {'name': 'config'},
            'nxResponses': off,
        })['result']
        self.assertTrue(config['available'])
        self.assertFalse(config['enabled'])

        status = run_ucode(COMPAT, {
            'operation': {'name': 'status'},
            'runtime': None,
            'device': 'wlan0',
            'nxResponses': nx_responses(fake_wifi(up=False, error=None)),
        })['result']
        self.assertTrue(status['available'])
        self.assertFalse(status['up'])
        self.assertFalse(status['enabled'])

        runtime = run_ucode(COMPAT, {
            'operation': {'name': 'runtime'},
            'nxResponses': nx_responses(fake_wifi(up=False, error=None)),
        })['result']
        self.assertEqual(runtime['wlan0']['up'], False)
        self.assertEqual(runtime['wlan0']['interfaces'], [])

        fields = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(fake_wifi(up=False, error=None)),
        })['result']
        self.assertEqual(fields['WiFiModuleSwitch'], '0')
        self.assertEqual(len(fields['ResponseList']), 1)

    def test_runtime_synthesizes_wireless_status_for_common_api_fallback(self):
        runtime = run_ucode(COMPAT, {
            'operation': {'name': 'runtime'},
            'nxResponses': nx_responses(),
        })['result']
        self.assertEqual(runtime, {
            'wlan0': {
                'up': True,
                'pending': False,
                'retry_setup_failed': False,
                'interfaces': [{'section': 'wlan0', 'ifname': 'wlan0'}],
                'errors': [],
            }
        })

    def test_backend_failure_is_reported_without_claiming_availability_or_success(self):
        missing = run_ucode(COMPAT, {
            'operation': {'name': 'config'},
            'nxResponses': {},
        })
        self.assertEqual(missing['result'], {'available': False, 'enabled': False})

        load_failure = run_ucode(COMPAT, {
            'operation': {'name': 'config'},
            'nxLoadThrows': True,
        })
        self.assertEqual(load_failure['result'], {'available': False, 'enabled': False})

        failed_set = run_ucode(COMPAT, {
            'operation': {'name': 'set', 'on': True},
            'contract': 'e5',
            'nxResponses': nx_responses(**{
                'POST /wifi': {'status': 503, 'ok': False, 'error': '热点开启未确认'},
            }),
        })['result']
        self.assertEqual(failed_set, {'ok': False, 'error': '热点开启未确认'})
        self.assertEqual(run_ucode(COMPAT, {
            'operation': {'name': 'set', 'on': 'yes'},
            'contract': 'e5',
            'nxResponses': nx_responses(),
        })['result'], {'ok': False, 'error': 'Invalid hotspot state'})


class UnifiedContracts(unittest.TestCase):
    def test_snapshot_is_the_sanitized_common_record(self):
        case = fixture('snapshot-active-5g.json')
        run = run_ucode(COMPAT, {
            'operation': {'name': 'snapshot'},
            'nxResponses': {'GET /snapshot': case['snapshot']},
        })
        self.assertEqual(run['result'], {
            'available': True,
            'configured': True,
            'enabled': True,
            'up': True,
            'iface': 'wlan0',
            'radio': 'wlan0',
            'device': 'wlan0',
            'section': 'wlan0',
            'ifname': 'wlan0',
            'owner': 'hostapd.wlan0',
            'manager': 'nx-e5',
            'ssid': 'NX302J-Fixture',
            'secured': True,
            'hidden': False,
            'encryption': 'psk2',
            'auth_mode': 'WPA2PSK',
            'max_clients': 8,
            'isolated': False,
            'channel': '36',
            'band': '5G',
            'freq': 5180,
            'qr_revision': 'fixture-active-5g',
            'revision': 'fixture-active-5g',
            'error': None,
            'clients_known': True,
            'clients': [{'via': 'wifi', 'mac': '02:00:00:00:00:01'}],
        })
        self.assertNotIn(case['key']['key'], json.dumps(run['result']))
        self.assertEqual([(c['method'], c['path']) for c in run['nxCalls']], [
            ('GET', '/snapshot')])

    def test_snapshot_covers_stopped_hidden_open_and_unavailable(self):
        cases = (
            ('snapshot-stopped-5g.json', True, False, False),
            ('snapshot-hidden-2g.json', True, True, True),
            ('snapshot-open-2g.json', True, False, True),
            ('snapshot-unavailable.json', False, False, False),
        )
        for filename, available, hidden, up in cases:
            with self.subTest(filename=filename):
                case = fixture(filename)
                result = run_ucode(COMPAT, {
                    'operation': {'name': 'snapshot'},
                    'nxResponses': {'GET /snapshot': case['snapshot']},
                })['result']
                self.assertEqual(result['available'], available)
                self.assertEqual(result['hidden'], hidden)
                self.assertEqual(result['up'], up)
                self.assertFalse(result['clients_known'])
                self.assertEqual(result['clients'], [])
                self.assertNotIn('key', result)
                self.assertNotIn('password', result)

    def test_snapshot_sanitizes_clients_and_fails_closed_on_invalid_entries(self):
        responses = nx_responses()
        responses['GET /snapshot']['clients'] = [{
            'via': 'wifi',
            'mac': 'AA:BB:CC:DD:EE:01',
            'hostname': 'sensitive-host',
            'ip_addr': '192.0.2.50',
            'password': FAKE_KEY,
        }]
        run = run_ucode(COMPAT, {
            'operation': {'name': 'snapshot'},
            'nxResponses': responses,
        })
        self.assertTrue(run['result']['clients_known'])
        self.assertEqual(run['result']['clients'], [
            {'via': 'wifi', 'mac': 'aa:bb:cc:dd:ee:01'},
        ])
        rendered = json.dumps(run['result'])
        self.assertNotIn('sensitive-host', rendered)
        self.assertNotIn('192.0.2.50', rendered)
        self.assertNotIn(FAKE_KEY, rendered)

        for clients in (
            {'not': 'a list'},
            [{'via': 'wifi', 'mac': 'not-a-mac'}],
            [{'via': 'usb', 'mac': 'aa:bb:cc:dd:ee:01'}],
            ['not-an-object'],
        ):
            with self.subTest(clients=clients):
                bad = nx_responses()
                bad['GET /snapshot']['clients'] = clients
                result = run_ucode(COMPAT, {
                    'operation': {'name': 'snapshot'},
                    'nxResponses': bad,
                })['result']
                self.assertTrue(result['available'])
                self.assertFalse(result['clients_known'])
                self.assertEqual(result['clients'], [])

    def test_raw_update_contract_skips_unchanged_fields(self):
        cases = fixture('update-cases.json')
        for case in cases:
            with self.subTest(case=case['name']):
                responses = nx_responses(**{
                    'POST /settings/hotspot': case['responses'],
                })
                run = run_ucode(COMPAT, {
                    'operation': {'name': 'update'},
                    'changes': case['changes'],
                    'nxResponses': responses,
                })
                self.assertEqual(run['result'], case['expected'])
                posts = [
                    call['body'] for call in run['nxCalls']
                    if call['path'] == '/settings/hotspot'
                ]
                self.assertNotIn(FAKE_NEW_KEY, json.dumps(run['result']))
                if case['name'] == 'ssid-only':
                    self.assertEqual(posts, [{
                        'id': 'ssid', 'value': 'NX302J-Fixture-Renamed',
                    }])
                    self.assertFalse(any(
                        call['path'] == '/wifi-key' for call in run['nxCalls']))
                elif case['name'] == 'password-only':
                    self.assertEqual(posts, [{
                        'id': 'key', 'value': FAKE_NEW_KEY,
                    }])
                elif case['name'] == 'combined':
                    self.assertEqual([post['id'] for post in posts], ['ssid', 'key'])
                elif case['name'] == 'password-failure-rolls-back-ssid':
                    self.assertEqual(posts, [
                        {'id': 'ssid', 'value': 'NX302J-Fixture-Renamed'},
                        {'id': 'key', 'value': FAKE_NEW_KEY},
                        {'id': 'ssid', 'value': 'NX302J-Fixture'},
                    ])
                else:
                    self.assertEqual(posts, [])

    def test_local_rpc_adapter_exposes_only_sanitized_status_and_mutations(self):
        listed = run_ucode(RPC, {
            'rpc': True,
            'argv': ['list'],
        })['result']
        self.assertEqual(listed, {
            'status': {},
            'set': {'enabled': False},
            'update': {'ssid': 'String', 'password': 'String'},
        })

        status = run_ucode(RPC, {
            'rpc': True,
            'argv': ['call', 'status'],
            'snapshotResult': fixture('snapshot-active-5g.json')['snapshot'],
        })['result']
        self.assertTrue(status['known'])
        self.assertNotIn('key', status)

        updated = run_ucode(RPC, {
            'rpc': True,
            'argv': ['call', 'update'],
            'stdin': json.dumps({'ssid': 'NX302J-Fixture-Renamed'}),
            'hotspotUpdateResult': {'ok': True, 'applied': ['ssid']},
        })['result']
        self.assertEqual(updated, {'ok': True, 'applied': ['ssid']})


class UfiProtocolMapping(unittest.TestCase):
    def test_ufi_fields_return_active_5ghz_access_point_and_base64_password(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(),
        })
        result = run['result']
        self.assertEqual(result['WiFiModuleSwitch'], '1')
        self.assertEqual(len(result['ResponseList']), 1)
        item = result['ResponseList'][0]
        self.assertEqual(item, {
            'AccessPointSwitchStatus': '1',
            'AccessPointIndex': 0,
            'ChipIndex': '1',
            'SSID': 'NX302J-Fixture',
            'Password': base64.b64encode(FAKE_KEY.encode('ascii')).decode('ascii'),
            'AuthMode': 'WPA2PSK',
            'ApMaxStationNumber': '8',
            'ApBroadcastDisabled': '0',
            'ApIsolate': '0',
            'QrImageUrl': '/linux/placeholder.svg',
        })
        self.assertNotIn(FAKE_KEY, json.dumps(result))
        self.assertEqual([(c['method'], c['path']) for c in run['nxCalls']], [
            ('GET', '/snapshot'), ('GET', '/wifi-key')])
        self.assertEqual(run['uciCalls'], [])
        self.assertEqual(run['systemCalls'], [])

    def test_ufi_fields_map_2ghz_hidden_open_ap_without_key_lookup(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(
                fake_wifi(secured=False, hidden=True, band='2G', channel='6', freq=2437),
                key_available=True,
            ),
        })
        item = run['result']['ResponseList'][0]
        self.assertEqual(item['ChipIndex'], '0')
        self.assertEqual(item['AuthMode'], 'OPEN')
        self.assertEqual(item['Password'], '')
        self.assertEqual(item['ApBroadcastDisabled'], '1')
        self.assertEqual([(c['method'], c['path']) for c in run['nxCalls']], [
            ('GET', '/snapshot')])

    def test_ufi_field_types_and_stopped_state_stay_consistent(self):
        active = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(),
        })['result']
        self.assertIsInstance(active['WiFiModuleSwitch'], str)
        item = active['ResponseList'][0]
        self.assertIs(type(item['AccessPointIndex']), int)
        for name in (
            'AccessPointSwitchStatus', 'ChipIndex', 'SSID', 'Password',
            'AuthMode', 'ApMaxStationNumber', 'ApBroadcastDisabled',
            'ApIsolate', 'QrImageUrl',
        ):
            self.assertIsInstance(item[name], str)
        self.assertEqual(item['AccessPointSwitchStatus'], active['WiFiModuleSwitch'])

        stopped = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(
                fake_wifi(up=False),
                **{'GET /snapshot': {
                    'known': True,
                    'wifi': fake_wifi(up=False),
                    'clients': [{'via': 'wifi', 'mac': 'aa:bb:cc:dd:ee:01'}],
                }},
            ),
        })['result']
        self.assertEqual(stopped['WiFiModuleSwitch'], '0')
        self.assertEqual(
            stopped['ResponseList'][0]['AccessPointSwitchStatus'], '0')
        snapshot = run_ucode(COMPAT, {
            'operation': {'name': 'snapshot'},
            'nxResponses': nx_responses(
                fake_wifi(up=False),
                **{'GET /snapshot': {
                    'known': True,
                    'wifi': fake_wifi(up=False),
                    'clients': [{'via': 'wifi', 'mac': 'aa:bb:cc:dd:ee:01'}],
                }},
            ),
        })['result']
        self.assertFalse(snapshot['clients_known'])
        self.assertEqual(snapshot['clients'], [])

    def test_ufi_fields_are_empty_when_hotspot_config_is_unavailable(self):
        result = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(fake_wifi(ssid='')),
        })['result']
        self.assertEqual(result, {'WiFiModuleSwitch': '0', 'ResponseList': []})

    def test_ufi_fields_report_stopped_access_point_consistently(self):
        result = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_fields'},
            'nxResponses': nx_responses(fake_wifi(up=False)),
        })['result']
        self.assertEqual(result['WiFiModuleSwitch'], '0')
        self.assertEqual(
            result['ResponseList'][0]['AccessPointSwitchStatus'], '0')

    def test_set_access_point_info_updates_ssid_then_password_via_nx(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': ufi_form(),
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [{'ok': True}, {'ok': True}],
            }),
        })
        self.assertEqual(run['result'], {
            'ok': True,
            'result': 'success',
            'applied': ['ssid', 'key'],
        })
        posts = [call for call in run['nxCalls'] if call['path'] == '/settings/hotspot']
        self.assertEqual(posts, [
            {'method': 'POST', 'path': '/settings/hotspot',
             'body': {'id': 'ssid', 'value': 'NX302J-Fixture-Renamed'}},
            {'method': 'POST', 'path': '/settings/hotspot',
             'body': {'id': 'key', 'value': FAKE_NEW_KEY}},
        ])
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(run['result']))
        self.assertEqual(run['uciCalls'], [])
        self.assertEqual(run['systemCalls'], [])

    def test_ufi_ssid_only_update_does_not_rewrite_an_identical_password(self):
        form = ufi_form(Password=base64.b64encode(FAKE_KEY.encode('ascii')).decode('ascii'))
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': form,
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [{'ok': True}],
            }),
        })
        self.assertEqual(run['result'], {
            'ok': True,
            'result': 'success',
            'applied': ['ssid'],
        })
        posts = [call['body'] for call in run['nxCalls']
                 if call['path'] == '/settings/hotspot']
        self.assertEqual(posts, [{
            'id': 'ssid',
            'value': 'NX302J-Fixture-Renamed',
        }])

    def test_ufi_ssid_only_update_allows_omitted_password(self):
        form = ufi_form()
        form.pop('Password')
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': form,
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [{'ok': True}],
            }),
        })
        self.assertEqual(run['result']['applied'], ['ssid'])
        self.assertFalse(any(
            call['path'] == '/wifi-key' for call in run['nxCalls']))

    def test_ufi_password_only_update_does_not_rewrite_the_ssid(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': ufi_form(SSID='NX302J-Fixture'),
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [{'ok': True}],
            }),
        })
        self.assertEqual(run['result'], {
            'ok': True,
            'result': 'success',
            'applied': ['key'],
        })
        posts = [call['body'] for call in run['nxCalls']
                 if call['path'] == '/settings/hotspot']
        self.assertEqual(posts, [{'id': 'key', 'value': FAKE_NEW_KEY}])

    def test_unsupported_fields_are_rejected_before_any_write(self):
        cases = [
            ('hidden', {'ApBroadcastDisabled': 1}, '隐藏 SSID'),
            ('max clients', {'ApMaxStationNumber': 12}, '最大客户端数'),
            ('auth switch', {'AuthMode': 'OPEN', 'EncrypType': 'NONE'}, '认证方式'),
            ('encryption mismatch', {'EncrypType': 'NONE'}, '加密方式'),
            ('isolation', {'ApIsolate': 1}, '隔离'),
            ('chip switch', {'ChipIndex': 0}, '频段'),
            ('index', {'AccessPointIndex': 1}, '索引'),
            ('unknown field', {'Unexpected': 'value'}, '不支持'),
        ]
        for label, changes, expected in cases:
            with self.subTest(label=label):
                run = run_ucode(COMPAT, {
                    'operation': {'name': 'ufi_action'},
                    'form': ufi_form(**changes),
                    'nxResponses': nx_responses(),
                })
                self.assertFalse(run['result']['ok'])
                self.assertIn(expected, run['result']['error'])
                self.assertFalse(any(c['path'] == '/settings/hotspot' for c in run['nxCalls']))
                encoded = ufi_form(**changes)['Password']
                self.assertNotIn(FAKE_NEW_KEY, json.dumps(run['result']))
                self.assertNotIn(encoded, json.dumps(run['result']))

    def test_open_hotspot_rejects_unexpected_password(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': ufi_form(
                SSID='NX302J-Fixture',
                AuthMode='OPEN',
                EncrypType='NONE',
                Password=base64.b64encode(b'FixtureOnly-9xA!').decode('ascii'),
            ),
            'nxResponses': nx_responses(fake_wifi(secured=False, hidden=False)),
        })
        self.assertEqual(run['result'], {'ok': False, 'error': '开放热点不接受密码'})
        self.assertFalse(any(c['path'] == '/settings/hotspot' for c in run['nxCalls']))

    def test_invalid_or_short_password_is_rejected_without_echo(self):
        for value in ('not-base64!', base64.b64encode(b'short').decode('ascii')):
            with self.subTest(value_len=len(value)):
                run = run_ucode(COMPAT, {
                    'operation': {'name': 'ufi_action'},
                    'form': ufi_form(Password=value),
                    'nxResponses': nx_responses(),
                })
                self.assertEqual(run['result'], {'ok': False, 'error': '热点密码格式无效'})
                self.assertFalse(any(c['path'] == '/settings/hotspot' for c in run['nxCalls']))
                self.assertNotIn(value, json.dumps(run['result']))

    def test_password_failure_rolls_back_a_renamed_ssid_without_leaking_secret(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': ufi_form(),
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [
                    {'ok': True},
                    {'status': 503, 'ok': False, 'error': '热点配置重载失败'},
                    {'ok': True},
                ],
            }),
        })
        self.assertEqual(run['result'], {
            'ok': False,
            'error': '热点密码更新失败',
        })
        posts = [call['body'] for call in run['nxCalls'] if call['path'] == '/settings/hotspot']
        self.assertEqual(posts, [
            {'id': 'ssid', 'value': 'NX302J-Fixture-Renamed'},
            {'id': 'key', 'value': FAKE_NEW_KEY},
            {'id': 'ssid', 'value': 'NX302J-Fixture'},
        ])
        encoded = base64.b64encode(FAKE_NEW_KEY.encode('ascii')).decode('ascii')
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(run['result']))
        self.assertNotIn(encoded, json.dumps(run['result']))

    def test_password_failure_reports_unconfirmed_ssid_rollback(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': ufi_form(),
            'nxResponses': nx_responses(**{
                'POST /settings/hotspot': [
                    {'ok': True},
                    {'ok': False},
                    {'ok': False},
                ],
            }),
        })
        self.assertEqual(run['result'], {
            'ok': False,
            'error': '热点密码更新失败，名称回退未确认',
        })
        encoded = base64.b64encode(FAKE_NEW_KEY.encode('ascii')).decode('ascii')
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(run['result']))
        self.assertNotIn(encoded, json.dumps(run['result']))

    def test_switch_module_action_delegates_to_nx_wifi_toggle(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': {'action': 'switchWiFiModule', 'SwitchOption': 0},
            'nxResponses': nx_responses(**{'POST /wifi': {'ok': True}}),
        })
        self.assertEqual(run['result'], {'ok': True, 'result': 'success'})
        self.assertIn({'method': 'POST', 'path': '/wifi', 'body': {'on': False}}, run['nxCalls'])

    def test_switch_chip_action_enables_matching_band(self):
        for wifi, chip in (
            (fake_wifi(up=False, band='5G', channel='36', freq=5180), 'chip2'),
            (fake_wifi(up=False, band='2G', channel='6', freq=2437), 'chip1'),
        ):
            with self.subTest(chip=chip):
                run = run_ucode(COMPAT, {
                    'operation': {'name': 'ufi_action'},
                    'form': {'action': 'switchWiFiChip', 'ChipEnum': chip, 'GuestEnable': 0},
                    'nxResponses': nx_responses(wifi, **{'POST /wifi': {'ok': True}}),
                })
                self.assertEqual(run['result'], {'ok': True, 'result': 'success'})
                self.assertIn(
                    {'method': 'POST', 'path': '/wifi', 'body': {'on': True}},
                    run['nxCalls'],
                )
                self.assertEqual(run['uciCalls'], [])
                self.assertEqual(run['systemCalls'], [])
                self.assertEqual(run['runCalls'], [])

    def test_switch_chip_action_rejects_other_band_without_toggle(self):
        run = run_ucode(COMPAT, {
            'operation': {'name': 'ufi_action'},
            'form': {'action': 'switchWiFiChip', 'ChipEnum': 'chip1', 'GuestEnable': 0},
            'nxResponses': nx_responses(fake_wifi(up=False, band='5G', channel='36', freq=5180)),
        })
        self.assertEqual(run['result'], {'ok': False, 'error': '无线频段切换不受支持'})
        self.assertFalse(any(c['path'] == '/wifi' for c in run['nxCalls']))

    def test_switch_chip_action_rejects_invalid_band_or_missing_config(self):
        for wifi, chip, expected in (
            (fake_wifi(), 'chip3', '无线频段参数无效'),
            (fake_wifi(), '', '无线频段参数无效'),
            (None, 'chip2', 'No hotspot configured'),
        ):
            with self.subTest(chip=chip, has_wifi=wifi is not None):
                scenario = {
                    'operation': {'name': 'ufi_action'},
                    'form': {'action': 'switchWiFiChip', 'ChipEnum': chip},
                }
                if wifi is None:
                    scenario['nxResponses'] = {'GET /snapshot': {'known': False}}
                else:
                    scenario['nxResponses'] = nx_responses(wifi)
                run = run_ucode(COMPAT, scenario)
                self.assertEqual(run['result'], {'ok': False, 'error': expected})
                self.assertFalse(any(c['path'] == '/wifi' for c in run['nxCalls']))

    def test_module_has_no_direct_config_or_service_side_effects(self):
        source = COMPAT.read_text(encoding='utf8')
        for forbidden in (
            "from 'uci'",
            "require('uci')",
            '/run/mu300-hostapd.conf',
            '/etc/mu300/hotspot.conf',
            '/etc/config/wireless',
            'get_clients',
            'system(',
            'popen(',
            'readfile(',
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertNotIn('(?:', source, 'libucode rejects non-capturing regex groups')

    def test_exported_functions_end_with_semicolons_for_ucode_modules(self):
        lines = COMPAT.read_text(encoding='utf8').splitlines()
        exported = 0
        for index, line in enumerate(lines):
            if not line.startswith('export function '):
                continue
            exported += 1
            closing = next(
                candidate
                for candidate in range(index + 1, len(lines))
                if lines[candidate] in ('}', '};')
            )
            self.assertEqual(
                lines[closing],
                '};',
                'exported ucode function requires a semicolon: ' + line,
            )
        self.assertEqual(exported, 8)


if __name__ == '__main__':
    unittest.main()
