"""Offline NX302J profile and registration checks; never connects to hardware.

Why this exists
---------------
The profile is the one file the toolchain relies on for this board, and it also
carries the four-state verdicts.  Two failure modes are worth a test rather than
a convention:

  * a stale `verified` entry claiming a capability that a later measurement
    disproved -- `wifi_scan_rx` was `true` for a while after `iw dev wlan0 scan`
    had started returning 0 BSS;
  * a device profile that exists on disk but was never registered, so
    build-release.py cannot see the board at all.

Run: python -m unittest discover -s devices/nx302j -p 'test_*.py'
"""
import json
import runpy
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]

CAPABILITIES = {
    'storage_ufs_4096', 'kernel_boots', 'usb_gadget_ncm',
    'wifi_scan_rx', 'wifi_tx_ap_multicast', 'wifi_completion_pop_reclaim',
    'wifi_ap_beacon', 'wifi_ap_wpa2_handshake',
    'bluetooth_hci', 'display_drm', 'touch_input',
    'cellular_data', 'battery_charging',
}


def profile():
    return json.loads((HERE / 'profile.json').read_text(encoding='utf-8'))


class Profile(unittest.TestCase):
    def test_identity_matches_the_measured_device(self):
        p = profile()
        self.assertEqual(p['profile'], 'nx302j')
        self.assertEqual(p['platform'], 'ums9620')
        self.assertEqual(p['android_device'], 'NX302J')
        self.assertEqual(p['android_board'], 'ums9620_2h10')
        self.assertEqual(p['product_line'], 'P720S15')
        self.assertEqual(p['storage_kind'], 'ufs')
        # 4096 is the logical block size the partition I/O discipline depends on;
        # reading or writing with any other bs gives inconsistent snapshots here.
        self.assertEqual(p['storage_logical_block_bytes'], 4096)

    def test_no_fixed_slot_or_encryption_policy_in_profile(self):
        p = profile()
        self.assertFalse({'android_slot', 'linux_slot', 'encrypted', 'encryption'} & p.keys())
        # Slots are Android's business and are read live from misc, never pinned
        # as policy here.  These two keys are observations with names that say so.
        self.assertEqual(p['active_slot_observed'], 'b')
        self.assertEqual(p['linux_boot_partition'], 'boot_a')

    def test_capability_flags_are_complete_and_boolean(self):
        p = profile()
        verified = p['verified']
        self.assertEqual(set(verified), CAPABILITIES)
        for name, value in verified.items():
            self.assertIsInstance(value, bool, name)

    def test_claims_do_not_outrun_measurements(self):
        p = profile()
        self.assertEqual({k for k, ok in p['verified'].items() if ok},
                         {'storage_ufs_4096', 'kernel_boots', 'usb_gadget_ncm', 'bluetooth_hci', 'display_drm',
                          'wifi_ap_beacon', 'wifi_ap_wpa2_handshake', 'touch_input'})
        self.assertTrue(p['trial']['cage_webkit_verified'])
        self.assertFalse(p['trial']['stable_fps_verified'])
        self.assertTrue(p['trial']['wifi_manual_load'])
        self.assertTrue(p['trial']['wifi_dhcp_client_verified'])
        self.assertEqual(p['trial']['touch_application_build'], 2100091131)
        self.assertTrue(p['verified']['touch_input'])
        self.assertFalse(p['trial']['touch_cold_boot_verified'])
        v = p['verified_7_2_8']
        # Measured 2026-11-23: a *managed* interface scans normally and receives
        # 99-101 BSS from firmware (51 entries / 48 SSIDs, both bands).  The
        # earlier "0 BSS" reading was a measurement error: wlan0 came up as
        # type __ap, and scanning on that vif makes the driver report 0 BSS
        # while the same phy answers 99-101 on a managed vif.  So RX is proven
        # and may be claimed.
        self.assertTrue(v['wifi_scan_rx'],
                        'managed-vif scan measured 99-101 BSS; keep it claimed')
        # AP multicast TX is proven by a device-side counter, not by inference:
        # with the instrumented module (104d8bbc) in a churn-free window,
        # 60 broadcasts raised wlan0 tx_packets 74 -> 148 while
        # sprd_xmit_data2cmd_wq stayed flat (delta 0), i.e. AP multicast takes
        # the flow-controlled data queue instead of CMD_TX_DATA.  That is
        # exactly what the wifi-tx patch exists to do.
        self.assertTrue(v['wifi_tx_ap_multicast'],
                        'counter delta 0 over +74 egress frames; keep it claimed')
        # The pop_work reclaim path is proven by fault injection, not by luck:
        # with nx302j_fail_pop=20 the reclaim branch ran exactly 20 times while
        # 49 more frames still egressed, with no FW_ERROR and no iface churn.
        self.assertTrue(v['wifi_completion_pop_reclaim'],
                        '20 forced failures reclaimed, traffic kept flowing')
        # AX211 association and routed HTTPS, DRM modes and touch input verified.
        self.assertTrue(v['wifi_ap_beacon'])
        self.assertTrue(v['wifi_ap_wpa2_handshake'])
        self.assertTrue(v['display_drm'])
        self.assertTrue(v['touch_input'])
        self.assertFalse(v['bluetooth_hci'])
        self.assertTrue(v['cellular_data'],
                        'ICMP 0% loss + HTTP OK + egress IP measured on a real SIM')
        # Charging was corrected from false to true on 2026-11-23: sc27xx-fgu
        # registers, bq256xx-charger reports Charging/online, capacity 100,
        # voltage 4411000 uV, current 253000..344000 uA across three samples,
        # and devices_deferred is empty (the old efuse/adc chain is gone).
        # The two 1.1 s "failed to get IIO channel" lines are retries that
        # succeeded, not a live fault.
        self.assertTrue(v['battery_charging'],
                        'fgu + bq256xx present, live current and voltage measured')
        self.assertEqual({k for k, on in v.items() if on},
                         {'storage_ufs_4096', 'kernel_boots', 'usb_gadget_ncm',
                          'wifi_scan_rx', 'wifi_tx_ap_multicast',
                          'wifi_completion_pop_reclaim', 'cellular_data',
                          'battery_charging', 'wifi_ap_beacon', 'wifi_ap_wpa2_handshake',
                          'display_drm', 'touch_input'})

    def test_release_ready_requires_every_capability(self):
        p = profile()
        self.assertTrue(p['bringup'])
        if any(not on for on in p['verified'].values()):
            self.assertFalse(p['release_ready'],
                             'release_ready must stay false while anything is unverified')


class Registration(unittest.TestCase):
    def test_handheld_stage_accepts_the_board(self):
        # stage() keeps its identity table as a local, so prove acceptance by
        # the error it does *not* raise: an unregistered profile is rejected by
        # the identity gate, while nx302j only stops at the host/root guard,
        # which sits after that gate.
        stage = runpy.run_path(str(TOP / 'devices/m8/stage.py'))['stage']
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError) as caught:
                stage(Path(directory), profile='not-a-board')
            self.assertIn('Unsupported UMS9620 handheld profile', str(caught.exception))
            with self.assertRaises(ValueError) as caught:
                stage(Path(directory), profile='nx302j')
            self.assertNotIn('Unsupported UMS9620 handheld profile',
                             str(caught.exception))
        source = (TOP / 'devices/m8/stage.py').read_text(encoding='utf-8')
        self.assertIn("'nx302j': ('努比亚小牛 NX302J', 'nx302j')", source)

    def test_packaging_knows_the_android_model(self):
        models = runpy.run_path(str(TOP / 'openwrt/build-profile-tf.py'))['MODELS']
        self.assertIn('nx302j', models)
        self.assertIn('ZTE NX302J', models['nx302j'])
        # The board must not borrow another board's entry.
        for name, value in models.items():
            if name != 'nx302j':
                self.assertNotIn('ZTE NX302J', value, name)


class Patchers(unittest.TestCase):
    def test_prepare_source_plans_every_patcher_once(self):
        api = runpy.run_path(str(HERE / 'prepare-source.py'))
        plan = api['PLAN']
        names = [patcher for patcher, _ in plan]
        self.assertEqual(len(names), len(set(names)))
        for patcher, module in plan:
            self.assertTrue((HERE / patcher).is_file(), patcher)
            self.assertIn(module, {'wcn_bsp', 'sprd_wlan_combo'})
        # of_gpio lives in the kernel tree, not the module tree.
        self.assertIn('of-gpio-suffix.py', api['KERNEL_PLAN'])
        self.assertNotIn('of-gpio-suffix.py', names)

    def test_every_patcher_is_importable(self):
        for patcher in [n for n, _ in runpy.run_path(
                str(HERE / 'prepare-source.py'))['PLAN']] + ['of-gpio-suffix.py']:
            api = runpy.run_path(str(HERE / patcher))
            self.assertTrue(callable(api['apply']), patcher)


if __name__ == '__main__':
    unittest.main()
