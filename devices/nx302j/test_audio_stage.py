"""Offline NX302J audio assembly regressions; no device or network access."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
MODULE_PATH = HERE / 'audio-stage.py'
STAGE = runpy.run_path(str(MODULE_PATH))
SHARED_VOLUME = TOP / 'openwrt/overlay/usr/libexec/e5-volume'
SHARED_UCM = TOP / 'rootfs/overlay/usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf'
ROUTE_MANIFEST = runpy.run_path(
    str(TOP / 'devices/common/build-screen-native.py'))['route_manifest']

ROUTE_XML = '''<audio>
  <devices>
    <handset><on>
      <ctl name="Speaker Function" val="1"/>
      <ctl name="AOL EAR Sel" val="AOL"/>
      <ctl name="AO Mixer AOL Switch" val="1"/>
      <ctl name="AO Mixer AOR Switch" val="1"/>
      <ctl name="DA AOR Switch" val="1"/>
    </on><off>
      <ctl name="Speaker Function" val="0"/>
      <ctl name="AOL EAR Sel" val="EAR"/>
    </off></handset>
    <speaker><on>
      <ctl name="Speaker Function" val="1"/>
      <ctl name="AOL EAR Sel" val="AOL"/>
      <ctl name="AO Mixer AOL Switch" val="1"/>
      <ctl name="AO Mixer AOR Switch" val="1"/>
      <ctl name="DA AOR Switch" val="1"/>
    </on><off>
      <ctl name="Speaker Function" val="0"/>
      <ctl name="AOL EAR Sel" val="EAR"/>
    </off></speaker>
    <main_mic><on>
      <ctl name="Mic Function" val="1"/>
      <ctl name="ADD0 DATA SEL" val="ADD0_DATA_MIC13"/>
      <ctl name="NX_MIC_PATH" val="own-mic"/>
    </on><off>
      <ctl name="Mic Function" val="0"/>
      <ctl name="ADD0 DATA SEL" val="ADD0_DATA_MIC13"/>
    </off></main_mic>
    <headphone3p><on>
      <ctl name="HP mix mode" val="0"/>
      <ctl name="HPL Mixer DACLHPL Switch" val="1"/>
      <ctl name="HPR Mixer DACRHPR Switch" val="1"/>
      <ctl name="HPL EAR Sel" val="HPL"/>
      <ctl name="HP Virt Switch" val="1"/>
      <ctl name="HeadPhone Function" val="1"/>
      <ctl name="HP_CROSSTALK_EN" val="1"/>
      <ctl name="HP_CROSSTALK_GAIN" val="16400" count="2"/>
    </on><off>
      <ctl name="HeadPhone Function" val="0"/>
      <ctl name="HP Virt Switch" val="0"/>
      <ctl name="HPL Mixer DACLHPL Switch" val="0"/>
      <ctl name="HPR Mixer DACRHPR Switch" val="0"/>
      <ctl name="HPL EAR Sel" val="EAR"/>
      <ctl name="HP_CROSSTALK_EN" val="0"/>
    </off></headphone3p>
    <headset-mic><on>
      <ctl name="ADD0 DATA SEL" val="ADD0_DATA_MIC12"/>
      <ctl name="ADC_1 Mixer HPMICPGA_1 Switch" val="1"/>
      <ctl name="ADC_2 Mixer HPMICPGA_2 Switch" val="1"/>
      <ctl name="HP Mic Function" val="1"/>
      <ctl name="AUD ADC0L Switch" val="1"/>
      <ctl name="AUD ADC0R Switch" val="1"/>
    </on><off>
      <ctl name="AUD ADC0L Switch" val="0"/>
      <ctl name="AUD ADC0R Switch" val="0"/>
      <ctl name="HP Mic Function" val="0"/>
      <ctl name="ADC_1 Mixer HPMICPGA_1 Switch" val="0"/>
      <ctl name="ADC_2 Mixer HPMICPGA_2 Switch" val="0"/>
      <ctl name="ADD0 DATA SEL" val="ADD0_DATA_MIC13"/>
    </off></headset-mic>
  </devices>
  <usecase_device>
    <voice_playback device="0x1"><on>
      <ctl name="aw87xxx_profile_switch_0" val="Receiver"/>
      <ctl name="NX_VOICE_SCENE" val="own-receiver"/>
    </on></voice_playback>
    <voice_playback device="0x2"><on>
      <ctl name="aw87xxx_profile_switch_0" val="Music"/>
      <ctl name="NX_VOICE_SCENE" val="own-speaker"/>
    </on></voice_playback>
  </usecase_device>
  <vbc_iis_mux>
    <only_codec_p><on>
      <ctl name="VBC_IIS_TX0_WD_SEL" val="WD_24BIT"/>
      <ctl name="VBC_IIS_MST_WIDTH_SET" val="WD_16BIT"/>
      <ctl name="NX_IIS_WIDTH" val="32" count="2"/>
    </on></only_codec_p>
    <only_codec_c><on>
      <ctl name="VBC_MUX_ADC1_IIS_PORT_SEL" val="VBC_IIS_PORT_IIS2"/>
      <ctl name="NX_CODEC_CAPTURE" val="iis2"/>
    </on></only_codec_c>
  </vbc_iis_mux>
</audio>
'''

VOICE_GAINS = {
    'Handset': {'NB1': 61, 'WB1': 59, 'SWB1': 57, 'FB1': 55},
    'Handsfree': {'NB1': 73, 'WB1': 71, 'SWB1': 69, 'FB1': 67},
}
EXPECTED_VOICE_VOLUME = {
    'steps': 12,
    'dac_gain': {
        '0': 61, '2': 59, '4': 57, '5': 55,
        '7': 73, '9': 71, '11': 69, '12': 67,
    },
}
CONFIG_XML = '<audio_config><voice_volume levels="0xc"/></audio_config>\n'
CODEC_XML = '''<codec><Music><Handsfree><Playback>
  <ao_playback_volume><volume6 val="0x5"/></ao_playback_volume>
  <dacs_playback_volume><volume6 val="0x2"/></dacs_playback_volume>
  <dacl_playback_volume><volume6 val="0x1"/></dacl_playback_volume>
  <ear_playback_volume><volume6 val="0xf"/></ear_playback_volume>
</Playback></Handsfree><Headset><Record>
  <adc1_capture_volume val="0x5"/>
  <adc2_capture_volume val="0x6"/>
</Record></Headset></Music></codec>
'''

INPUT_PATHS = {
    'route': Path('lib/firmware/nx302j-audio_route.xml'),
    'pga': Path('lib/firmware/nx302j-audio_pga.xml'),
    'config': Path('lib/firmware/nx302j-audio_config.xml'),
    'codec': Path('lib/firmware/codec.xml'),
}
ROUTES_PATH = Path('usr/share/e5/voice-routes.json')
MEDIA_MAX_PATH = Path('lib/firmware/nx302j-media-max')
VOLUME_PATH = Path('usr/libexec/e5-volume')
UCM_PATH = Path('usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf')


def pga_xml(gains=None, maximum='0x53'):
    gains = gains or VOICE_GAINS
    voice = []
    for device in ('Handset', 'Handsfree'):
        for band in ('NB1', 'WB1', 'SWB1', 'FB1'):
            value = gains[device][band]
            curve = ''.join(f'<volume{i} val="{value}"/>' for i in range(1, 16))
            voice.append(f'<{device}><{band}><VBC_DAC1_DG>{curve}'
                         f'</VBC_DAC1_DG></{band}></{device}>')
    return (
        '<audio_pga><Audio>' + ''.join(voice) + '</Audio>'
        '<Music><Handsfree><Playback><VBC_DAC0_DG>'
        f'<volume0 val="{maximum}"/>'
        '</VBC_DAC0_DG></Playback></Handsfree></Music></audio_pga>\n'
    )


class AudioStage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.restore()

    def put(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = data if isinstance(data, bytes) else data.encode('utf-8')
        path.write_bytes(raw)
        return path

    def restore(self):
        self.put('etc/e5/device-profile', 'nx302j\n')
        self.put(VOLUME_PATH, SHARED_VOLUME.read_bytes())
        self.put(UCM_PATH, SHARED_UCM.read_bytes())
        self.put(ROUTES_PATH, ROUTE_MANIFEST())
        self.put(INPUT_PATHS['route'], ROUTE_XML)
        self.put(INPUT_PATHS['pga'], pga_xml())
        self.put(INPUT_PATHS['config'], CONFIG_XML)
        self.put(INPUT_PATHS['codec'], CODEC_XML)
        media = self.root / MEDIA_MAX_PATH
        if media.exists():
            media.unlink()

    def snapshot(self):
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob('*') if path.is_file()
        }

    def reject(self, pattern, mutate):
        self.restore()
        mutate()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, pattern):
            STAGE['stage_audio'](self.root)
        self.assertEqual(self.snapshot(), before)

    def test_own_capture_drives_real_audio_assembly_and_is_idempotent(self):
        before_manifest = json.loads((self.root / ROUTES_PATH).read_text(encoding='utf-8'))
        volume = self.root / VOLUME_PATH
        if os.name != 'nt':
            volume.chmod(0o755)
            volume_mode = stat.S_IMODE(volume.stat().st_mode)

        STAGE['stage_audio'](self.root)
        first = self.snapshot()
        routes = json.loads((self.root / ROUTES_PATH).read_text(encoding='utf-8'))

        self.assertEqual(routes['GAINS'], before_manifest['GAINS'])
        self.assertEqual(routes['BLUETOOTH'], before_manifest['BLUETOOTH'])
        self.assertEqual(routes['RECEIVER'], before_manifest['RECEIVER'])
        self.assertEqual(routes['ROUTES']['S_VOICE_P_CODEC SWITCH'], 'on')
        self.assertEqual(routes['ROUTES']['NX_MIC_PATH'], 'own-mic')
        self.assertEqual(routes['RECEIVER_AOL']['NX_VOICE_SCENE'], 'own-receiver')
        self.assertEqual(routes['RECEIVER_AOL']['aw87xxx_profile_switch_0'], 'Receiver')
        self.assertEqual(routes['RECEIVER_AOL']['Earpiece Function'], 'off')
        self.assertEqual(routes['RECEIVER_AOL']['EAR_HPL Mixer DACHPL Switch'], 'off')
        self.assertEqual(routes['RECEIVER_AOL']['HPL EAR Sel'], 'HPL')
        self.assertEqual(routes['RECEIVER_AOL']['AOL EAR Sel'], 'AOL')
        self.assertEqual(routes['RECEIVER_AOL']['Speaker Function'], '1')
        self.assertEqual(routes['SPEAKER']['AO Mixer AOL Switch'], '1')
        self.assertEqual(routes['SPEAKER']['NX_VOICE_SCENE'], 'own-speaker')
        self.assertEqual(routes['SPEAKER']['aw87xxx_profile_switch_0'], 'Music')
        self.assertEqual(routes['SPEAKER']['Earpiece Function'], 'off')
        self.assertEqual(routes['SPEAKER']['Speaker Function'], '1')
        self.assertEqual(routes['CODEC_IIS']['VBC_IIS_TX0_WD_SEL'], 'WD_24BIT')
        self.assertEqual(routes['CODEC_IIS']['VBC_IIS_MST_WIDTH_SET'], 'MST_WD_16BIT')
        self.assertEqual(routes['CODEC_IIS']['NX_IIS_WIDTH'], '32,32')
        self.assertEqual(routes['CODEC_IIS']['NX_CODEC_CAPTURE'], 'iis2')
        self.assertEqual(routes['VOICE_VOLUME'], EXPECTED_VOICE_VOLUME)
        self.assertEqual((self.root / MEDIA_MAX_PATH).read_bytes(), b'83\n')
        self.assertEqual((self.root / STAGE['RECEIVER_WIRING_FILE']).read_bytes(), b'aol\n')

        volume_text = volume.read_text(encoding='utf-8')
        self.assertIn('HW_MAX=$(cat /lib/firmware/nx302j-media-max) || exit 1\n', volume_text)
        self.assertIn('HW_MAX - (MAX - $1) * 2', volume_text)
        self.assertIn('&& g=$HW_MAX', volume_text)
        self.assertNotIn('echo $((39 - (MAX - $1) * 2))', volume_text)
        self.assertNotIn('&& g=39', volume_text)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(volume.stat().st_mode), volume_mode)

        ucm = (self.root / UCM_PATH).read_text(encoding='utf-8')
        verb = ucm.split('SectionDevice.', 1)[0]
        self.assertEqual(verb.count('# begin NX302J factory codec IIS route'), 1)
        self.assertEqual(ucm.count('# begin NX302J factory codec IIS route'), 1)
        self.assertIn("cset \"name='VBC_IIS_MST_WIDTH_SET' MST_WD_16BIT\"", verb)
        self.assertIn("cset \"name='NX_IIS_WIDTH' 32,32\"", verb)
        self.assertIn("name='VBC DAC0 DG Set' 83,83", ucm)
        self.assertIn("name='AO Gain AO Playback Volume' 5", ucm)
        self.assertIn("name='DAC Gain DAC Playback Volume' 2", ucm)
        self.assertNotIn('39,39', ucm)
        self.assertIn('SectionDevice."Speaker"', ucm)
        self.assertIn('SectionDevice."Earpiece"', ucm)
        self.assertIn('SectionDevice."Headphones"', ucm)
        self.assertIn('SectionDevice."Mic"', ucm)
        self.assertIn('SectionDevice."Headset Mic"', ucm)
        self.assertIn('JackControl "Headset Jack"', ucm)
        self.assertIn("cset \"name='AOL EAR Sel' AOL\"", ucm)
        self.assertIn("cset \"name='HeadPhone Function' on\"", ucm)
        self.assertIn("cset \"name='HP_3P_CROSSTALK_EN' on\"", ucm)
        self.assertIn("cset \"name='HP_4P_CROSSTALK_EN' on\"", ucm)
        self.assertIn("cset \"name='HP_3P_CROSSTALK_GAIN' 16400,16400\"", ucm)
        self.assertIn("cset \"name='HP_4P_CROSSTALK_GAIN' 16400,16400\"", ucm)
        self.assertNotIn("name='HP_CROSSTALK_EN'", ucm)
        self.assertNotIn("name='HP_CROSSTALK_GAIN'", ucm)
        self.assertIn("cset \"name='ADC_1 Gain ADC_1 Capture Volume' 5\"", ucm)
        self.assertIn("cset \"name='ADC_2 Gain ADC_2 Capture Volume' 6\"", ucm)

        STAGE['stage_audio'](self.root)
        self.assertEqual(self.snapshot(), first)

    def test_missing_board_inputs_are_explicit_and_atomic(self):
        cases = (
            ('route', 'nx302j-audio_route.xml'),
            ('pga', 'nx302j-audio_pga.xml'),
            ('config', 'nx302j-audio_config.xml'),
            ('codec', 'codec.xml'),
        )
        for key, filename in cases:
            with self.subTest(missing=key):
                self.restore()
                (self.root / INPUT_PATHS[key]).unlink()
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, 'board-specific audio parameters') as caught:
                    STAGE['stage_audio'](self.root)
                self.assertIn(filename, str(caught.exception))
                self.assertEqual(self.snapshot(), before)
                self.assertFalse((self.root / MEDIA_MAX_PATH).exists())

        self.restore()
        for path in INPUT_PATHS.values():
            (self.root / path).unlink()
        with self.assertRaises(ValueError) as caught:
            STAGE['stage_audio'](self.root)
        for path in INPUT_PATHS.values():
            self.assertIn(path.name, str(caught.exception))

    def test_explicit_board_inputs_can_replace_default_locations(self):
        captured = self.root / INPUT_PATHS['route']
        alternate = self.root / 'captured/nx302j-audio_route.xml'
        alternate.parent.mkdir(parents=True)
        alternate.write_bytes(captured.read_bytes())
        captured.unlink()
        STAGE['stage_audio'](self.root, route=alternate)
        routes = json.loads((self.root / ROUTES_PATH).read_text(encoding='utf-8'))
        self.assertEqual(routes['ROUTES']['NX_MIC_PATH'], 'own-mic')

    def test_wrong_profile_and_incomplete_shared_inputs_refused(self):
        def wrong_profile():
            self.put('etc/e5/device-profile', 'changxing60\n')
        self.reject('expected nx302j', wrong_profile)

        def malformed_manifest():
            self.put(ROUTES_PATH, '{bad json')
        self.reject('Invalid shared voice route manifest', malformed_manifest)

        def incomplete_manifest():
            manifest = json.loads(ROUTE_MANIFEST())
            del manifest['BLUETOOTH']
            self.put(ROUTES_PATH, json.dumps(manifest))
        self.reject('BLUETOOTH must be an object', incomplete_manifest)

        def donor_volume_patch():
            text = (self.root / VOLUME_PATH).read_text(encoding='utf-8')
            self.put(VOLUME_PATH, text.replace('MAX=15\n', 'MAX=15\nHW_MAX=15\n', 1))
        self.reject('another board-specific HW_MAX', donor_volume_patch)

        def missing_gain_anchor():
            text = (self.root / UCM_PATH).read_text(encoding='utf-8')
            line = "\t\tcset \"name='VBC DAC0 DG Set' 39,39\"\n"
            self.assertIn(line, text)
            self.put(UCM_PATH, text.replace(line, '', 1))
        self.reject('Missing NX302J UCM gain control: VBC DAC0 DG Set', missing_gain_anchor)

    def test_invalid_route_controls_and_pa_modes_rejected(self):
        self.reject('Missing NX302J audio route: devices/handset/on',
                    lambda: self.put(INPUT_PATHS['route'], '<audio/>\n'))

        def empty_mic():
            start = ROUTE_XML.index('<main_mic><on>') + len('<main_mic>')
            end = ROUTE_XML.index('</on>', start) + len('</on>')
            text = ROUTE_XML[:start] + '<on></on>' + ROUTE_XML[end:]
            self.put(INPUT_PATHS['route'], text)
        self.reject('Empty NX302J audio route: devices/main_mic/on', empty_mic)

        def mismatched_transducer():
            self.put(INPUT_PATHS['route'], ROUTE_XML.replace(
                '<speaker><on>\n      <ctl name="Speaker Function" val="1"/>',
                '<speaker><on>\n      <ctl name="Speaker Function" val="0"/>', 1))
        self.reject('no longer share the verified AOL transducer', mismatched_transducer)

        self.reject('Invalid NX302J route control syntax',
                    lambda: self.put(INPUT_PATHS['route'], ROUTE_XML.replace('own-mic', "bad'value")))
        self.reject('Invalid NX302J route control count',
                    lambda: self.put(INPUT_PATHS['route'], ROUTE_XML.replace('count="2"', 'count="0"')))
        self.reject('Invalid NX302J receiver PA profile',
                    lambda: self.put(INPUT_PATHS['route'],
                                     ROUTE_XML.replace('val="Receiver"', 'val="Other"')))
        self.reject('Invalid NX302J speaker PA profile',
                    lambda: self.put(INPUT_PATHS['route'],
                                     ROUTE_XML.replace('profile_switch_0" val="Music"',
                                                       'profile_switch_0" val="Other"')))
        self.reject('Unsafe XML',
                    lambda: self.put(INPUT_PATHS['route'], '<!DOCTYPE audio>' + ROUTE_XML))

    def test_invalid_pga_config_and_codec_ranges_rejected(self):
        self.reject('Unsupported NX302J voice volume levels',
                    lambda: self.put(INPUT_PATHS['config'], CONFIG_XML.replace('0xc', '16')))

        def nonuniform_curve():
            text = pga_xml().replace('<volume2 val="61"/>', '<volume2 val="59"/>', 1)
            self.put(INPUT_PATHS['pga'], text)
        self.reject('Unsupported NX302J voice PGA curve', nonuniform_curve)

        def low_curve():
            self.put(INPUT_PATHS['pga'], pga_xml().replace('val="61"', 'val="13"'))
        self.reject('Unsupported NX302J voice PGA curve', low_curve)

        def missing_curve_entry():
            self.put(INPUT_PATHS['pga'], pga_xml().replace('<volume15 val="61"/>', '', 1))
        self.reject('Missing NX302J voice PGA entry', missing_curve_entry)

        self.reject('Invalid NX302J media gain',
                    lambda: self.put(INPUT_PATHS['pga'], pga_xml(maximum='128')))
        self.reject('Invalid NX302J codec gains',
                    lambda: self.put(INPUT_PATHS['codec'],
                                     CODEC_XML.replace('<volume6 val="0x5"/>',
                                                       '<volume6 val="8"/>')))
        self.reject('Invalid NX302J codec gains',
                    lambda: self.put(INPUT_PATHS['codec'],
                                     CODEC_XML.replace('<volume6 val="0x2"/>',
                                                       '<volume6 val="4"/>')))
        self.reject('Invalid NX302J codec gains',
                    lambda: self.put(INPUT_PATHS['codec'],
                                     CODEC_XML.replace('adc1_capture_volume val="0x5"',
                                                       'adc1_capture_volume val="0x8"')))

    def test_uni_handsfree_curve_uses_conservative_scalar(self):
        import xml.etree.ElementTree as ET
        pga = ET.fromstring(pga_xml())
        for band in ('NB1', 'WB1'):
            for i, node in enumerate(pga.find(f'Audio/Handsfree/{band}/VBC_DAC1_DG'), 1):
                node.set('val', '0x1a' if i < 10 else '0x19')
        self.put(INPUT_PATHS['pga'], ET.tostring(pga, encoding='unicode'))
        self.put(INPUT_PATHS['config'], CONFIG_XML.replace('0xc', '10'))
        STAGE['stage_audio'](self.root)
        voice = json.loads((self.root / ROUTES_PATH).read_bytes())['VOICE_VOLUME']
        self.assertEqual(voice['steps'], 10)
        self.assertEqual([voice['dac_gain'][key] for key in ('7','9')], [25,25])

    def test_changed_inputs_update_outputs_without_duplicate_ucm_block(self):
        STAGE['stage_audio'](self.root)
        first_volume = (self.root / VOLUME_PATH).read_bytes()
        changes = {name: dict(values) for name, values in VOICE_GAINS.items()}
        changes['Handset']['NB1'] = 62
        self.put(INPUT_PATHS['pga'], pga_xml(changes, maximum='0x54'))
        self.put(INPUT_PATHS['codec'],
                 CODEC_XML.replace('val="0x5"', 'val="0x6"').replace('val="0x2"', 'val="0x3"'))

        STAGE['stage_audio'](self.root)
        routes = json.loads((self.root / ROUTES_PATH).read_text(encoding='utf-8'))
        self.assertEqual(routes['VOICE_VOLUME']['dac_gain']['0'], 62)
        self.assertEqual((self.root / MEDIA_MAX_PATH).read_bytes(), b'84\n')
        self.assertEqual((self.root / VOLUME_PATH).read_bytes(), first_volume)
        ucm = (self.root / UCM_PATH).read_text(encoding='utf-8')
        self.assertEqual(ucm.count('# begin NX302J factory codec IIS route'), 1)
        self.assertIn("name='VBC DAC0 DG Set' 84,84", ucm)
        self.assertIn("name='AO Gain AO Playback Volume' 6", ucm)
        self.assertIn("name='DAC Gain DAC Playback Volume' 3", ucm)
        self.assertNotIn('83,83', ucm)

        second = self.snapshot()
        STAGE['stage_audio'](self.root)
        self.assertEqual(self.snapshot(), second)

    def test_cli_reports_success_and_explicit_missing_parameters(self):
        command = [sys.executable, '-B', '-X', 'utf8', str(MODULE_PATH),
                   '--root', str(self.root)]
        success = subprocess.run(command, cwd=str(HERE), capture_output=True,
                                 text=True, encoding='utf-8', check=False)
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertTrue((self.root / MEDIA_MAX_PATH).is_file())

        self.restore()
        (self.root / INPUT_PATHS['route']).unlink()
        before = self.snapshot()
        failure = subprocess.run(command, cwd=str(HERE), capture_output=True,
                                 text=True, encoding='utf-8', check=False)
        self.assertEqual(failure.returncode, 2)
        self.assertIn('nx302j-audio_route.xml', failure.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_no_other_board_calibration_is_embedded(self):
        source = MODULE_PATH.read_text(encoding='utf-8')
        for forbidden in ('changxing60', 'yuanhang41s', 'y60-audio',
                          '39 - (MAX - $1) * 2', '&& g=39'):
            self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
