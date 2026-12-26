"""Offline NX302J 6.18 sound, AGDSP dependency and service regressions."""
from __future__ import annotations

import io
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
PROJECT = TOP.parent
MODULE_PATH = HERE / 'sound-lts.py'
SOUND = runpy.run_path(str(MODULE_PATH))
STAGE_AUDIO = runpy.run_path(str(HERE / 'audio-stage.py'))['stage_audio']
ROUTE_MANIFEST = runpy.run_path(
    str(TOP / 'devices/common/build-screen-native.py'))['route_manifest']()

CANDIDATE = PROJECT / 'artifacts/nx-display/native/lts2/candidate8'
CANDIDATE10 = PROJECT / 'artifacts/nx-display/native/lts2/candidate10'
CALIBRATION = PROJECT / 'artifacts/nx-display/native/lts2/audio'
RELEASE = '6.18.54-nx302j-lts3'
MODULES_TAR = CANDIDATE / 'modules.tar'
CANDIDATE_CONFIG = CANDIDATE / 'config'


def corrected_candidate():
    """Clone candidate8 metadata with the required dynamic-minor config."""
    temporary = Path(tempfile.mkdtemp(prefix='nx302j-audio-candidate-'))
    target = temporary / 'candidate8'
    target.mkdir()
    config_text = CANDIDATE_CONFIG.read_text(encoding='utf-8').replace(
        '# CONFIG_SND_DYNAMIC_MINORS is not set',
        'CONFIG_SND_DYNAMIC_MINORS=y',
    )
    config_bytes = config_text.encode('utf-8')
    (target / 'config').write_bytes(config_bytes)
    for path in CANDIDATE.iterdir():
        if not path.is_file() or path.name in {
                'config', 'container-support.json', 'SHA256SUMS'}:
            continue
        try:
            os.link(path, target / path.name)
        except OSError:
            shutil.copy2(path, target / path.name)
    if (CANDIDATE / 'modules').is_dir():
        target_modules = target / 'modules'
        shutil.copytree(CANDIDATE / 'modules', target_modules)
    support = json.loads((CANDIDATE / 'container-support.json').read_text(
        encoding='utf-8'))
    support['sha256']['config'] = hashlib.sha256(config_bytes).hexdigest()
    (target / 'container-support.json').write_text(
        json.dumps(support, indent=2) + '\n', encoding='utf-8')
    sums = []
    for line in (CANDIDATE / 'SHA256SUMS').read_text(
            encoding='utf-8').splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[1].strip() == 'config':
            line = support['sha256']['config'] + '  config'
        sums.append(line)
    (target / 'SHA256SUMS').write_text('\n'.join(sums) + '\n', encoding='utf-8')
    return temporary, target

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


def snapshot(root):
    result = {}
    for path in root.rglob('*'):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ('link', os.readlink(path).replace('\\', '/'))
        elif path.is_file():
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != 'nt' else None
            result[relative] = ('file', path.read_bytes(), mode)
    return result


def make_root():
    root = Path(tempfile.mkdtemp(prefix='nx302j-sound-test-'))
    profile = root / 'etc/e5/device-profile'
    profile.parent.mkdir(parents=True)
    profile.write_text('nx302j\n', encoding='utf-8')
    return root


def make_shared_root():
    root = make_root()
    (root / VOLUME_PATH).parent.mkdir(parents=True)
    (root / VOLUME_PATH).write_bytes(
        (TOP / 'openwrt/overlay/usr/libexec/e5-volume').read_bytes())
    (root / UCM_PATH).parent.mkdir(parents=True)
    (root / UCM_PATH).write_bytes(
        (TOP / 'rootfs/overlay/usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf').read_bytes())
    (root / ROUTES_PATH).parent.mkdir(parents=True)
    (root / ROUTES_PATH).write_bytes(
        ROUTE_MANIFEST if isinstance(ROUTE_MANIFEST, bytes)
        else ROUTE_MANIFEST.encode('utf-8'))
    return root


def fake_module(name, depends='', vermagic=RELEASE + ' SMP mod_unload aarch64',
                aliases=()):
    entries = [
        'name=' + name.replace('-', '_'),
        'depends=' + depends,
        'vermagic=' + vermagic,
    ]
    entries.extend('alias=' + alias for alias in aliases)
    modinfo = b'\0'.join(item.encode('utf-8') for item in entries) + b'\0'
    strings = b'\0.shstrtab\0.modinfo\0'
    str_offset = 64
    info_offset = str_offset + len(strings)
    shoff = (info_offset + len(modinfo) + 7) & ~7
    ident = b'\x7fELF' + bytes((2, 1, 1, 0)) + bytes(8)
    header = ident + struct.pack(
        '<HHIQQQIHHHHHH', 2, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 1)
    blank = bytes(64)
    names_section = struct.pack(
        '<IIQQQQIIQQ', 1, 3, 0, 0, str_offset, len(strings), 0, 0, 1, 0)
    info_section = struct.pack(
        '<IIQQQQIIQQ', 11, 1, 0, 0, info_offset, len(modinfo), 0, 0, 1, 0)
    data = header + strings + modinfo
    data += bytes(shoff - len(data))
    return data + blank + names_section + info_section


def write_tar(path, members):
    with tarfile.open(path, 'w') as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def make_candidate(root, config_text):
    root.mkdir(parents=True)
    release = RELEASE
    module_data = fake_module('nx302j_test_audio')
    (root / 'kernel.release').write_text(release + '\n', encoding='utf-8')
    (root / 'config').write_text(config_text, encoding='utf-8')
    (root / 'Image.lk').write_bytes(b'candidate-image-lk')
    write_tar(root / 'modules.tar', {
        'lib/modules/' + release + '/nx302j_test_audio.ko': module_data,
    })
    (root / 'modules').mkdir()
    (root / 'modules' / 'nx302j_test_audio.ko').write_bytes(module_data)
    baseline = {
        'sha256': '1' * 64,
        'profile': 'nx302j',
        'source_commit': SOUND['_expected_source_commit'](),
    }
    (root / 'baseline.json').write_text(
        json.dumps(baseline, indent=2) + '\n', encoding='utf-8')
    files = {
        'Image.lk': (root / 'Image.lk').read_bytes(),
        'config': (root / 'config').read_bytes(),
        'modules.tar': (root / 'modules.tar').read_bytes(),
        'modules/nx302j_test_audio.ko': module_data,
    }
    sums = [
        sha256_bytes(data) + '  ' + name for name, data in files.items()
    ]
    (root / 'SHA256SUMS').write_text('\n'.join(sums) + '\n', encoding='utf-8')
    support = {
        'release': release,
        'sha256': {name: sha256_bytes(data) for name, data in files.items()},
    }
    (root / 'container-support.json').write_text(
        json.dumps(support, indent=2) + '\n', encoding='utf-8')
    return root


@unittest.skipUnless(
    MODULES_TAR.is_file() and CANDIDATE_CONFIG.is_file() and CALIBRATION.is_dir(),
    'candidate8 or captured NX302J calibration artifacts are absent')
class SoundLts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = SOUND['read_modules'](MODULES_TAR, release=RELEASE)
        cls.records, cls.ordered, cls.release = SOUND['resolve_modules'](
            MODULES_TAR, release=RELEASE)
        cls.candidate_tmp, cls.candidate = corrected_candidate()
        cls.addClassCleanup(shutil.rmtree, cls.candidate_tmp, True)
        cls.config_text = (cls.candidate / 'config').read_text(encoding='utf-8')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='nx302j-sound-case-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'root'
        profile = self.root / 'etc/e5/device-profile'
        profile.parent.mkdir(parents=True)
        profile.write_text('nx302j\n', encoding='utf-8')

    def stage(self, root, **kwargs):
        return SOUND['stage_sound'](
            root, self.candidate / 'modules.tar', release=RELEASE,
            candidate_config=self.candidate / 'config', **kwargs)

    def test_aw87xxx_linkage_is_required_even_with_matching_aliases(self):
        for key, symbol in [('codec_ump9620', b'aw87xxx_add_codec_controls'),
                            ('card', b'aw87xxx_show_current_profile'),
                            ('pa_aw87xxx', b'__ksymtab_aw87xxx_set_profile')]:
            with self.subTest(key=key):
                records = self.records.copy()
                name = 'snd_soc_sprd_' + key
                original = records[name]
                changed = original.data.replace(symbol, b'x' * len(symbol))
                self.assertNotEqual(changed, original.data)
                records[name] = replace(original, data=changed)
                with self.assertRaisesRegex(ValueError, 'AW87xxx linkage'):
                    SOUND['validate_sound_aliases'](records)

    def test_source_and_compiled_audio_gates_cover_real_components(self):
        source = SOUND['validate_source_coverage']()
        self.assertTrue(source['covered'])
        self.assertTrue(source['idempotent'])
        self.assertTrue(source['preserves_unrelated_source'])
        self.assertTrue(source['prepare_lts_uses_nx302j_patches'])
        compiled = SOUND['validate_compiled_audio'](self.records, self.ordered)
        self.assertEqual(compiled['closure_modules'], 26)
        self.assertTrue(compiled['real_codec']['probe_symbols'])
        self.assertEqual(
            compiled['pcm_platform']['compiled_providers'],
            ['snd-soc-sprd-platform.ko', 'sprd-dmaengine-pcm.ko'])
        self.assertEqual(
            compiled['pcm_platform']['excluded'],
            ['snd-soc-sprd-platform.ko'])
        self.assertTrue(compiled['fe_st_voice']['compiled_capability'])
        self.assertFalse(compiled['fe_st_voice']['literal_present'])
        self.assertEqual(compiled['fe_st_voice']['runtime_enumeration'], 'not_verified')
        self.assertIn('aud_send_cmd', compiled['agdsp']['command'])

        cases = (
            ('snd_soc_sprd_codec_ump9620', b'sprd_codec_soc_probe',
             'Real UMP9620 codec'),
            ('snd_soc_sprd_pa_aw87xxx', b'aw87xxx_acf.bin',
             'AW87xxx PA'),
            ('snd_soc_sprd_card', b'extral_iic_pa_en',
             'NX302J sound card AW87xxx hook'),
            ('sipc_core', b'smsg_ch_open', 'AGDSP sipc-core'),
            ('agdsp_pd', b'agdsp_set_mboxchan', 'AGDSP power domain'),
            ('audio_sipc', b'out,cmd =%d id:%d ret-value:%d,repeat_count=%d',
             'AGDSP audio_sipc'),
            ('sprd_audcp_boot', b'agdsp_store', 'AGDSP boot loader'),
            ('snd_soc_sprd_vbc_fe', b'FE_DAI_VOICE_P',
             'FE_ST_VOICE VBC front end'),
            ('snd_soc_sprd_vbc_v4', b'scene_voice_pcm_startup',
             'FE_ST_VOICE VBC backend'),
            ('sprd_platform_pcm_routing', b'S_VOICE_P_CODEC',
             'FE_ST_VOICE PCM routing'),
        )
        for key, needle, error in cases:
            with self.subTest(module=key):
                records = self.records.copy()
                original = records[key]
                changed = original.data.replace(needle, b'x' * len(needle))
                self.assertNotEqual(changed, original.data)
                records[key] = replace(original, data=changed)
                with self.assertRaisesRegex(ValueError, error):
                    SOUND['validate_compiled_audio'](records, self.ordered)

    def test_platform_driver_conflict_selects_one_provider_and_blocks_legacy(self):
        compiled = SOUND['validate_compiled_audio'](self.records, self.ordered)
        self.assertEqual(
            compiled['pcm_platform']['selected'], 'sprd-dmaengine-pcm.ko')

        selected = self.records['sprd_dmaengine_pcm']
        records = self.records.copy()
        records[selected.key] = replace(
            selected,
            aliases=tuple(
                alias for alias in selected.aliases
                if 'sharkl5-pcm-platform' not in alias
            ),
        )
        with self.assertRaisesRegex(ValueError, 'lacks unisoc,sharkl5-pcm-platform'):
            SOUND['validate_compiled_audio'](records, self.ordered)

        records = self.records.copy()
        records['sprd_unknown_pcm'] = replace(
            selected, name='sprd-unknown-pcm', filename='sprd-unknown-pcm.ko')
        with self.assertRaisesRegex(
                ValueError, 'Unexpected sprd-pcm-audio provider modules'):
            SOUND['validate_compiled_audio'](records, self.ordered)

        modprobe = SOUND['build_modprobe']()
        self.assertIn('blacklist snd-soc-sprd-platform\n', modprobe)
        self.assertEqual(
            SOUND['_validate_modprobe'](modprobe),
            {
                'selected': 'sprd-dmaengine-pcm',
                'blacklisted': 'snd-soc-sprd-platform',
            })
        with self.assertRaisesRegex(ValueError, 'does not blacklist legacy PCM'):
            SOUND['_validate_modprobe'](
                modprobe.replace('blacklist snd-soc-sprd-platform\n', ''))

    def test_candidate10_records_conflict_and_missing_pa_hook_separately(self):
        if not (CANDIDATE10 / 'modules.tar').is_file():
            self.skipTest('candidate10 is absent')
        records, ordered, release = SOUND['resolve_modules'](
            CANDIDATE10 / 'modules.tar', release=RELEASE)
        self.assertEqual(release, RELEASE)
        platform = SOUND['validate_pcm_platform_provider'](records, ordered)
        self.assertEqual(platform['selected'], 'sprd-dmaengine-pcm.ko')
        self.assertEqual(
            platform['compiled_providers'],
            ['snd-soc-sprd-platform.ko', 'sprd-dmaengine-pcm.ko'])
        self.assertEqual(platform['excluded'], ['snd-soc-sprd-platform.ko'])
        with self.assertRaisesRegex(
                ValueError,
                'snd-soc-sprd-card.ko missing AW87xxx linkage: '
                'aw87xxx_show_current_profile'):
            SOUND['validate_compiled_audio'](records, ordered)

    def test_candidate_manifest_tar_and_flat_module_integrity(self):
        base = Path(self.tmp.name) / 'candidate'
        make_candidate(base, self.config_text)
        report = SOUND['validate_candidate'](
            base, release=RELEASE, modules=base / 'modules.tar',
            config=base / 'config')
        self.assertEqual(report['tar_members_verified'], 1)
        self.assertEqual(report['flat_modules_verified'], 1)
        self.assertEqual(report['sha256sums_verified'], 4)

        flat = base / 'modules' / 'nx302j_test_audio.ko'
        original = flat.read_bytes()
        changed = original + b'changed'
        flat.write_bytes(changed)
        sums_path = base / 'SHA256SUMS'
        original_sums = sums_path.read_text(encoding='utf-8')
        sums_path.write_text(original_sums.replace(
            sha256_bytes(original), sha256_bytes(changed)), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'flat module hash mismatch'):
            SOUND['validate_candidate'](base, release=RELEASE)
        flat.write_bytes(original)
        sums_path.write_text(original_sums, encoding='utf-8')

        baseline = base / 'baseline.json'
        baseline_data = json.loads(baseline.read_text(encoding='utf-8'))
        baseline_data['source_commit'] = 'f' * 40
        baseline.write_text(json.dumps(baseline_data), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'does not match LTS baseline'):
            SOUND['validate_candidate'](base, release=RELEASE)
        baseline_data['source_commit'] = SOUND['_expected_source_commit']()
        baseline.write_text(json.dumps(baseline_data), encoding='utf-8')

        support = base / 'container-support.json'
        support_data = json.loads(support.read_text(encoding='utf-8'))
        del support_data['sha256']['modules/nx302j_test_audio.ko']
        support.write_text(json.dumps(support_data), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'module list does not match'):
            SOUND['validate_candidate'](base, release=RELEASE)

    def test_shadow_output_gates_reject_wrong_routes_gains_and_scripts(self):
        root = make_shared_root().resolve()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        blobs = SOUND['_collect_inputs'](HERE, CALIBRATION, {})
        shared = SOUND['_shared_payloads'](root)
        SOUND['_preflight_audio'](
            shared, SOUND['INPUT_PATHS'], blobs, ordered=self.ordered,
            release=RELEASE, service_text=SOUND['build_service'](self.ordered))
        STAGE_AUDIO(
            root,
            route=CALIBRATION / 'audio_route.xml',
            pga=CALIBRATION / 'audio_pga.xml',
            config=CALIBRATION / 'audio_config.xml',
            codec=CALIBRATION / 'codec.xml')
        details = SOUND['_validate_generated_audio'](root, blobs)
        self.assertEqual(details['media_max'], 34)
        self.assertEqual(details['voice_volume']['steps'], 10)

        for relative, mutation in (
                (MEDIA_MAX_PATH, lambda p: p.write_bytes(b'39\n')),
                (ROUTES_PATH, lambda p: p.write_text(
                    p.read_text(encoding='utf-8').replace(
                        '"aw87xxx_profile_switch_0":"Music"',
                        '"aw87xxx_profile_switch_0":"Off"'), encoding='utf-8')),
                (UCM_PATH, lambda p: p.write_text(
                    p.read_text(encoding='utf-8').replace(
                        "name='AO Gain AO Playback Volume' 6",
                        "name='AO Gain AO Playback Volume' 2"), encoding='utf-8')),
                (VOLUME_PATH, lambda p: p.write_text(
                    p.read_text(encoding='utf-8').replace(
                        '&& g=$HW_MAX', '&& g=39'), encoding='utf-8'))):
            with self.subTest(path=relative.as_posix()):
                target = root / relative
                saved = target.read_bytes()
                mutation(target)
                with self.assertRaisesRegex(ValueError, 'Staged NX302J'):
                    SOUND['_validate_generated_audio'](root, blobs)
                target.write_bytes(saved)

        before = snapshot(self.root)
        stage_function = SOUND['stage_sound']
        globals_map = stage_function.__globals__
        original_gate = globals_map['_validate_generated_audio']
        def reject_output(*_args, **_kwargs):
            raise ValueError('injected staged output gate failure')
        globals_map['_validate_generated_audio'] = reject_output
        try:
            with self.assertRaisesRegex(
                    ValueError, 'injected staged output gate failure'):
                self.stage(self.root, calibration=CALIBRATION)
        finally:
            globals_map['_validate_generated_audio'] = original_gate
        self.assertEqual(snapshot(self.root), before)

    def test_candidate8_aliases_dependencies_and_config(self):
        nodes = SOUND['validate_sound_aliases'](self.records)
        self.assertEqual(
            [(item['node'], item['compatible'], item['matched']) for item in nodes],
            [
                ('sound@0', 'unisoc,vbc-v4-codec-sc2730', True),
                ('sound@1', 'unisoc,i2s-null-codec', False),
            ])
        card = self.records['snd_soc_sprd_card']
        self.assertTrue(SOUND['alias_matches'](
            card.aliases, 'unisoc,vbc-v4-codec-sc2730'))
        self.assertFalse(SOUND['alias_matches'](
            card.aliases, 'unisoc,i2s-null-codec'))

        order = [record.filename for record in self.ordered]
        self.assertEqual(len(order), 26)
        self.assertNotIn('snd-soc-sprd-pdm-r2p0.ko', order)
        self.assertNotIn('snd-soc-sprd-pdm-r2p0.ko', self.records)
        index = {
            key: order.index(record.filename)
            for record in self.ordered
            for key in {SOUND['normalize_name'](Path(record.filename).stem), record.key}
        }
        for record in self.ordered:
            for dependency in record.depends:
                self.assertLess(
                    index[SOUND['normalize_name'](dependency)],
                    order.index(record.filename))
        self.assertLess(index['sipc_core'], index['agdsp_pd'])
        self.assertLess(index['agdsp_pd'], index['audio_sipc'])
        self.assertLess(index['audio_sipc'], index['sprd_audcp_boot'])
        self.assertLess(index['snd_soc_sprd_card'], index['snd_soc_sprd_vbc_v4'])
        self.assertLess(index['snd_soc_sprd_vbc_v4'], index['snd_soc_sprd_vbc_fe'])
        self.assertLess(index['audio_sipc'], index['sprd_dmaengine_pcm'])
        self.assertLess(index['snd_soc_sprd_card'], index['sprd_dmaengine_pcm'])

        self.assertEqual(
            SOUND['validate_config'](self.config_text),
            {'required': 35, 'disabled': 1})
        with self.assertRaisesRegex(ValueError, 'CONFIG_SND_DYNAMIC_MINORS=y'):
            SOUND['validate_config'](self.config_text.replace(
                'CONFIG_SND_DYNAMIC_MINORS=y',
                '# CONFIG_SND_DYNAMIC_MINORS is not set'))
        with self.assertRaisesRegex(ValueError, 'CONFIG_SND_SOC_UNISOC_CARD=m'):
            SOUND['validate_config'](self.config_text.replace(
                'CONFIG_SND_SOC_UNISOC_CARD=m', 'CONFIG_SND_SOC_UNISOC_CARD=n'))
        with self.assertRaisesRegex(ValueError, 'PDM_R2P0 must stay unset'):
            SOUND['validate_config'](self.config_text.replace(
                '# CONFIG_SND_SOC_UNISOC_PDM_R2P0 is not set',
                'CONFIG_SND_SOC_UNISOC_PDM_R2P0=m'))

    def test_actual_calibration_matches_audio_stage_and_stages_real_modules(self):
        result = self.stage(self.root, calibration=CALIBRATION)
        self.assertEqual(result['release'], RELEASE)
        self.assertEqual(len(result['module_order']), 26)

        reference = make_shared_root()
        self.addCleanup(shutil.rmtree, reference, ignore_errors=True)
        STAGE_AUDIO(
            reference,
            route=CALIBRATION / 'audio_route.xml',
            pga=CALIBRATION / 'audio_pga.xml',
            config=CALIBRATION / 'audio_config.xml',
            codec=CALIBRATION / 'codec.xml')
        for relative in (
                ROUTES_PATH, MEDIA_MAX_PATH, VOLUME_PATH, UCM_PATH,
                Path('etc/e5/receiver-wiring')):
            self.assertEqual(
                (self.root / relative).read_bytes(),
                (reference / relative).read_bytes(),
                relative.as_posix())

        routes = json.loads((self.root / ROUTES_PATH).read_text(encoding='utf-8'))
        self.assertEqual((self.root / MEDIA_MAX_PATH).read_bytes(), b'34\n')
        self.assertEqual(routes['VOICE_VOLUME'], {
            'steps': 10,
            'dac_gain': {
                '0': 25, '2': 25, '4': 24, '5': 24,
                '7': 25, '9': 25, '11': 24, '12': 24,
            },
        })
        self.assertEqual(routes['RECEIVER_AOL']['aw87xxx_profile_switch_0'], 'Receiver')
        self.assertEqual(routes['RECEIVER_AOL']['Earpiece Function'], 'off')
        self.assertEqual(routes['RECEIVER_AOL']['EAR_HPL Mixer DACHPL Switch'], 'off')
        self.assertEqual(routes['RECEIVER_AOL']['AOL EAR Sel'], 'AOL')
        self.assertEqual(routes['RECEIVER_AOL']['Speaker Function'], '1')
        self.assertEqual(routes['SPEAKER']['aw87xxx_profile_switch_0'], 'Music')
        self.assertEqual((self.root / 'etc/e5/receiver-wiring').read_text(
            encoding='utf-8').strip(), 'aol')
        ucm = (self.root / UCM_PATH).read_text(encoding='utf-8')
        self.assertIn("name='VBC DAC0 DG Set' 34,34", ucm)
        self.assertIn('SectionDevice."Headphones"', ucm)
        self.assertIn('SectionDevice."Headset Mic"', ucm)
        self.assertIn('JackControl "Headset Jack"', ucm)
        self.assertIn("name='ADC_1 Gain ADC_1 Capture Volume' 5", ucm)
        self.assertIn("name='ADC_2 Gain ADC_2 Capture Volume' 6", ucm)
        self.assertNotIn('39,39', ucm)
        volume = (self.root / VOLUME_PATH).read_text(encoding='utf-8')
        self.assertIn('HW_MAX=$(cat /lib/firmware/nx302j-media-max)', volume)

        for key, relative in SOUND['INPUT_PATHS'].items():
            self.assertEqual(
                (self.root / relative).read_bytes(),
                (CALIBRATION / SOUND['CALIBRATION_SOURCES'][key]).read_bytes())
        for key, relative in SOUND['CALIBRATION_DESTS'].items():
            self.assertEqual(
                (self.root / relative).read_bytes(),
                (CALIBRATION / SOUND['CALIBRATION_SOURCES'][key]).read_bytes())

        module_dir = self.root / 'lib/modules' / RELEASE
        for record in self.ordered:
            self.assertEqual(
                (module_dir / 'audio' / record.filename).read_bytes(), record.data)
            self.assertEqual(record.vermagic.split()[0], RELEASE)
        order_lines = (module_dir / 'modules.order').read_text(encoding='utf-8').splitlines()
        self.assertEqual(
            order_lines,
            ['audio/' + record.filename for record in self.ordered])
        dep_text = (module_dir / 'modules.dep').read_text(encoding='utf-8')
        self.assertIn(
            'audio/snd-soc-sprd-vbc-fe.ko: '
            'audio/mcdt_hw_r2p0.ko audio/snd-soc-sprd-vbc-v4.ko\n', dep_text)
        for line in dep_text.splitlines():
            module, dependencies = line.split(': ', 1)
            self.assertTrue((module_dir / module).is_file())
            for dependency in dependencies.split():
                self.assertTrue((module_dir / dependency).is_file())
        aliases = (module_dir / 'modules.alias').read_text(encoding='utf-8')
        self.assertIn(
            'alias of:N*T*Cunisoc,vbc-v4-codec-sc2730 snd_soc_sprd_card', aliases)
        self.assertIn(
            'alias platform:asoc-sprd-card snd_soc_sprd_card', aliases)
        self.assertIn(
            'alias platform:sprd-audio sprd_dmaengine_pcm', aliases)
        self.assertNotIn('snd_soc_sprd_platform', aliases)
        self.assertFalse((module_dir / 'audio/snd-soc-sprd-platform.ko').exists())

        service = (self.root / 'opt/e5/e5-audio-dsp').read_text(encoding='utf-8')
        self.assertIn('PART_BYNAME=/dev/block/by-name/l_agdsp_b', service)
        self.assertIn('bs=4096 count=1536', service)
        self.assertEqual(
            SOUND['AGDSP_B_SHA256'],
            'dbb0e0001dfccbdd14f86d6c327df42f14aebdaf855dfca05cb21ac113cf62f0')
        self.assertIn(
            "sha256sum \"$FW\" 2>/dev/null | awk '{print $1}'", service)
        sha_check = service.index(SOUND['AGDSP_B_SHA256'])
        self.assertLess(sha_check, service.index('echo 1 > "$BOOT/stop"'))
        self.assertLess(
            sha_check, service.index('dd if="$FW" of="$BOOT/agdsp"'))
        self.assertNotIn('mmcblk0p26', service)
        self.assertIn('drv=/sys/bus/platform/drivers/vbc-rxpx-codec-sc27xx', service)
        self.assertIn('echo sound@0 > "$drv/unbind"', service)
        self.assertIn('amixer -q -c "$card" cset name=SYS_IIS0 vbc_iis3', service)
        self.assertNotIn('mmcblk0p26', service)
        self.assertNotIn('snd-soc-sprd-pdm-r2p0', service)
        modules_line = service.split('MODULES="', 1)[1].split('"', 1)[0]
        modules = modules_line.split()
        self.assertEqual(modules, result['module_order'])
        self.assertLess(
            modules.index('snd-soc-sprd-codec-ump9620-power'),
            modules.index('snd-soc-sprd-codec-ump9620'))
        self.assertLess(
            modules.index('snd-soc-sprd-codec-ump9620-power-dev'),
            modules.index('snd-soc-sprd-codec-ump9620'))
        softdep = (self.root / 'etc/modprobe.d/e5-audio.conf').read_text(encoding='utf-8')
        self.assertIn(
            'softdep snd-soc-sprd-codec-ump9620 pre: '
            'snd-soc-sprd-codec-ump9620-power '
            'snd-soc-sprd-codec-ump9620-power-dev', softdep)
        self.assertIn('blacklist snd-soc-sprd-platform\n', softdep)
        for relative, target in SOUND['SYMLINKS'].items():
            path = self.root / relative
            self.assertTrue(path.is_symlink(), relative.as_posix())
            self.assertEqual(os.readlink(path).replace('\\', '/'), target)
        for relative in (
                'etc/init.d/e5-audio', 'etc/config/e5-audio',
                'opt/e5/e5-ctl-raw',
                'etc/systemd/system/e5-audio.service',
                'etc/wireplumber/wireplumber.conf.d/50-e5-sprdphone.conf',
                'etc/systemd/system/alsa-restore.service',
                'etc/udev/rules.d/90-alsa-restore.rules',
                'usr/share/alsa/ucm2/conf.d/sprdphone-sc273/sprdphone-sc2730.conf'):
            self.assertTrue((self.root / relative).is_file(), relative)
        if os.name != 'nt':
            for relative in (
                    'opt/e5/e5-audio-dsp', 'opt/e5/e5-ctl-raw',
                    'usr/libexec/e5-volume', 'etc/init.d/e5-audio'):
                self.assertTrue((self.root / relative).stat().st_mode & 0o111)

        sh = shutil.which('sh')
        if sh:
            for relative in ('opt/e5/e5-audio-dsp', 'etc/init.d/e5-audio'):
                checked = subprocess.run(
                    [sh, '-n', str(self.root / relative)],
                    capture_output=True, text=True, check=False)
                self.assertEqual(checked.returncode, 0, checked.stderr)

        first = snapshot(self.root)
        self.stage(self.root, calibration=CALIBRATION)
        self.assertEqual(snapshot(self.root), first)

    def test_stock_pulseaudio_autostart_links_are_removed(self):
        rc_d = self.root / 'etc/rc.d'
        rc_d.mkdir(parents=True)
        for name in ('S99pulseaudio', 'K65pulseaudio'):
            path = rc_d / name
            try:
                path.symlink_to('../init.d/pulseaudio')
            except OSError as exc:
                self.skipTest('symlink creation unavailable: ' + str(exc))
        result = self.stage(self.root, calibration=CALIBRATION)
        self.assertEqual(
            result['removed_service_links'],
            ['etc/rc.d/K65pulseaudio', 'etc/rc.d/S99pulseaudio'],
        )
        self.assertFalse((rc_d / 'S99pulseaudio').is_symlink())
        self.assertFalse((rc_d / 'K65pulseaudio').is_symlink())
        audio_link = rc_d / 'S97e5-audio'
        self.assertTrue(audio_link.is_symlink())
        self.assertEqual(os.readlink(audio_link).replace('\\', '/'), '../init.d/e5-audio')

    def test_complete_root_keeps_other_module_indexes_and_audio_subdir(self):
        module_dir = self.root / 'lib/modules' / RELEASE
        (module_dir / 'audio').mkdir(parents=True)
        (module_dir / 'kernel/drivers/vendor').mkdir(parents=True)
        (module_dir / 'other-driver.ko').write_bytes(b'other-driver')
        (module_dir / 'kernel/drivers/vendor/vendor.ko').write_bytes(b'vendor')
        (module_dir / 'audio/vendor-audio.ko').write_bytes(b'vendor-audio')

        seed_order = [
            'other-driver.ko',
            'audio/vendor-audio.ko',
            'kernel/drivers/vendor/vendor.ko',
            'audio/snd-soc-sprd-platform.ko',
            'audio/unisoc-mailbox.ko',
        ]
        seed_dep = [
            'other-driver.ko:',
            'audio/vendor-audio.ko: other-driver.ko',
            'kernel/drivers/vendor/vendor.ko: other-driver.ko',
            'audio/snd-soc-sprd-platform.ko:',
            'audio/unisoc-mailbox.ko: stale-dependency.ko',
        ]
        seed_alias = [
            '# Aliases extracted from modules themselves.',
            'alias platform:vendor-driver vendor_driver',
            'alias old:nx-audio snd_soc_sprd_card',
            'alias platform:sprd-audio snd_soc_sprd_platform',
        ]
        (module_dir / 'modules.order').write_text(
            '\n'.join(seed_order) + '\n', encoding='utf-8')
        (module_dir / 'modules.dep').write_text(
            '\n'.join(seed_dep) + '\n', encoding='utf-8')
        (module_dir / 'modules.alias').write_text(
            '\n'.join(seed_alias) + '\n', encoding='utf-8')

        payloads = SOUND['_module_payloads'](self.ordered, RELEASE)
        self.stage(self.root, calibration=CALIBRATION)

        self.assertEqual(
            (module_dir / 'other-driver.ko').read_bytes(), b'other-driver')
        self.assertEqual(
            (module_dir / 'kernel/drivers/vendor/vendor.ko').read_bytes(),
            b'vendor')
        self.assertEqual(
            (module_dir / 'audio/vendor-audio.ko').read_bytes(),
            b'vendor-audio')
        for record in self.ordered:
            self.assertEqual(
                (module_dir / 'audio' / record.filename).read_bytes(),
                record.data)
            self.assertFalse((module_dir / record.filename).exists())

        self.assertEqual(
            (module_dir / 'modules.order').read_text(
                encoding='utf-8').splitlines(),
            seed_order[:3] + payloads['modules.order'].splitlines())
        self.assertEqual(
            (module_dir / 'modules.dep').read_text(
                encoding='utf-8').splitlines(),
            seed_dep[:3] + payloads['modules.dep'].splitlines())
        audio_aliases = [
            line for line in payloads['modules.alias'].splitlines()
            if line and not line.startswith('#')
        ]
        self.assertEqual(
            (module_dir / 'modules.alias').read_text(
                encoding='utf-8').splitlines(),
            seed_alias[:2] + audio_aliases)
        merged_aliases = (module_dir / 'modules.alias').read_text(encoding='utf-8')
        self.assertNotIn('old:nx-audio', merged_aliases)
        self.assertNotIn('snd_soc_sprd_platform', merged_aliases)

        first = snapshot(self.root)
        self.stage(self.root, calibration=CALIBRATION)
        self.assertEqual(snapshot(self.root), first)

    def test_corrupted_agdsp_b_firmware_fails_before_any_root_write(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-bad-agdsp-') as folder:
            bad = Path(folder) / 'calibration'
            shutil.copytree(CALIBRATION, bad)
            firmware = bad / 'l_agdsp_b.bin'
            data = bytearray(firmware.read_bytes())
            self.assertEqual(len(data), SOUND['AGDSP_B_SIZE'])
            data[-1] ^= 1
            firmware.write_bytes(data)
            self.assertEqual(len(firmware.read_bytes()), SOUND['AGDSP_B_SIZE'])
            before = snapshot(self.root)
            with self.assertRaisesRegex(
                    ValueError, 'Unexpected NX302J AGDSP B firmware'):
                self.stage(self.root, calibration=bad)
            self.assertEqual(snapshot(self.root), before)

    def test_bad_inputs_fail_before_any_root_write(self):
        root = make_root()
        try:
            before = snapshot(root)
            with self.assertRaisesRegex(
                    ValueError, 'Missing NX302J board-specific audio parameters'):
                self.stage(root)
            self.assertEqual(snapshot(root), before)

            profile = root / 'etc/e5/device-profile'
            profile.write_text('changxing60\n', encoding='utf-8')
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'expected nx302j'):
                self.stage(root, calibration=CALIBRATION)
            self.assertEqual(snapshot(root), before)

            profile.write_text('nx302j\n', encoding='utf-8')
            bad = Path(tempfile.mkdtemp(prefix='nx302j-bad-cal-'))
            self.addCleanup(shutil.rmtree, bad, ignore_errors=True)
            for source in CALIBRATION.iterdir():
                if source.is_file():
                    shutil.copy2(source, bad / source.name)
            route = bad / 'audio_route.xml'
            tree = ET.parse(route)
            control = tree.find(
                "usecase_device/voice_playback[@device='0x1']/on/"
                "ctl[@name='aw87xxx_profile_switch_0']")
            self.assertIsNotNone(control)
            control.set('val', 'Other')
            tree.write(route, encoding='utf-8', xml_declaration=False)
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'Invalid NX302J receiver PA profile'):
                self.stage(root, calibration=bad)
            self.assertEqual(snapshot(root), before)

            (bad / 'audio_structure').unlink()
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'Missing NX302J calibration file'):
                self.stage(root, calibration=bad)
            self.assertEqual(snapshot(root), before)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_synthetic_module_validation(self):
        folder = Path(self.tmp.name)
        good = folder / 'good.tar'
        write_tar(good, {
            'lib/modules/' + RELEASE + '/a.ko': fake_module('a', depends='b'),
            'lib/modules/' + RELEASE + '/b.ko': fake_module('b'),
        })
        _, ordered, release = SOUND['resolve_modules'](
            good, release=RELEASE, requested=('a',))
        self.assertEqual([record.filename for record in ordered], ['b.ko', 'a.ko'])
        self.assertEqual(release, RELEASE)

        missing = folder / 'missing.tar'
        write_tar(missing, {
            'lib/modules/' + RELEASE + '/a.ko': fake_module('a', depends='absent'),
        })
        with self.assertRaisesRegex(ValueError, 'Missing kernel module dependency: absent'):
            SOUND['resolve_modules'](missing, release=RELEASE, requested=('a',))

        cycle = folder / 'cycle.tar'
        write_tar(cycle, {
            'lib/modules/' + RELEASE + '/a.ko': fake_module('a', depends='b'),
            'lib/modules/' + RELEASE + '/b.ko': fake_module('b', depends='a'),
        })
        with self.assertRaisesRegex(ValueError, 'dependency cycle'):
            SOUND['resolve_modules'](cycle, release=RELEASE, requested=('a',))

        wrong = folder / 'wrong.tar'
        write_tar(wrong, {
            'lib/modules/' + RELEASE + '/a.ko':
                fake_module('a', vermagic='6.12.0-donor SMP aarch64'),
        })
        with self.assertRaisesRegex(ValueError, 'targets 6.12.0-donor'):
            SOUND['read_modules'](wrong, release=RELEASE)

        broken = folder / 'broken.tar'
        write_tar(broken, {
            'lib/modules/' + RELEASE + '/bad.ko': b'not an ELF module',
        })
        with self.assertRaisesRegex(ValueError, 'Invalid kernel module ELF header'):
            SOUND['read_modules'](broken, release=RELEASE)

    def test_cli_check_and_atomic_failure(self):
        checked = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(MODULE_PATH), 'check',
             '--modules', str(self.candidate / 'modules.tar'), '--release', RELEASE,
             '--config', str(self.candidate / 'config'), '--calibration', str(CALIBRATION)],
            cwd=str(HERE), capture_output=True, text=True, encoding='utf-8',
            check=False)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        report = json.loads(checked.stdout)
        self.assertEqual(report['board'], 'nx302j')
        self.assertEqual(report['release'], RELEASE)
        self.assertEqual(len(report['modules']), 26)
        self.assertTrue(report['sound_nodes'][0]['matched'])
        self.assertFalse(report['sound_nodes'][1]['matched'])
        self.assertEqual(report['calibration'], 'validated')

        root = make_root()
        try:
            before = snapshot(root)
            failed = subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(MODULE_PATH), 'stage',
                 '--root', str(root), '--modules', str(self.candidate / 'modules.tar'),
                 '--release', RELEASE],
                cwd=str(HERE), capture_output=True, text=True, encoding='utf-8',
                check=False)
            self.assertEqual(failed.returncode, 2)
            self.assertIn('board-specific audio parameters', failed.stderr)
            self.assertEqual(snapshot(root), before)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
