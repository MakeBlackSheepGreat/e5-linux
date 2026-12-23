"""NX302J build-entry integration tests for the local audio source patches."""
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
PREPARE = runpy.run_path(str(HERE / 'prepare-lts.py'))
BUILD_KERNEL = runpy.run_path(str(HERE / 'build-kernel.py'))
LOCAL_AUDIO = runpy.run_path(str(HERE / 'audio.py'))
LOCAL_DAPM = runpy.run_path(str(HERE / 'audio-dapm.py'))
LEGACY_AUDIO = runpy.run_path(str(HERE.parent / 'changxing60' / 'audio.py'))
LEGACY_AUDIO_MARKER = (
    '/* P720S20: register the stock AW87xxx Receiver/Music controls. */')


CODEC_STUB = (
    'static int sprd_codec_soc_probe(struct snd_soc_component *codec)\n'
    '{\n\tint ret;\n\treturn 0;\n}\n/* power down chip */\n'
    'UNCHANGED\n'
)
HOOK_STUB = runpy.run_path(str(HERE / 'test_audio_dapm.py'))['fixture']()


def normalized(text):
    return text.replace('\r\n', '\n')


class PrepareLtsAudioIntegration(unittest.TestCase):
    def test_candidate_delivery_excludes_legacy_pcm_provider(self):
        names = BUILD_KERNEL["delivery_module_names"]([
            "drivers/snd-soc-sprd-card.ko",
            "sound/soc/sprd/snd-soc-sprd-platform.ko",
            "sound/soc/sprd/sprd-dmaengine-pcm.ko",
        ])
        self.assertEqual(names, [
            "snd-soc-sprd-card.ko",
            "sprd-dmaengine-pcm.ko",
        ])

    def test_clean_build_uses_nx_display_contract(self):
        self.assertNotIn(
            'test_display_handoff.py',
            BUILD_KERNEL['COMMON_DISPLAY_VALIDATORS'],
        )
        source = (HERE / 'build-kernel.py').read_text(encoding='utf-8')
        self.assertIn("display_lts['audit_sources'](kernel)", source)

    def test_prepare_uses_local_audio_patches_in_final_order(self):
        calls = []

        def fake_run_path(path):
            calls.append(Path(path).resolve())

            def record(_name):
                def action(*_args, **_kwargs):
                    return None
                return action

            return {
                key: record(key)
                for key in ('install', 'apply', 'prepare')
            }

        with tempfile.TemporaryDirectory(prefix='nx302j-prepare-test-') as folder:
            root = Path(folder).resolve()
            with patch('subprocess.check_output', side_effect=[PREPARE['REV'], '']), \
                    patch('subprocess.run') as apply_patch, patch('runpy.run_path', side_effect=fake_run_path):
                PREPARE['prepare'](root, vendor=root / 'vendor-kernel')
                self.assertIn(b'sc27xx_efuse_fixup_dt_cell_info', apply_patch.call_args.kwargs['input'])
                self.assertIn((HERE / 'sipa-lts.py').resolve(), calls)
                self.assertIn((HERE / 'charge-recovery-lts.py').resolve(), calls)
                self.assertIn((HERE / 'fuel-gauge-lts.py').resolve(), calls)

        self.assertEqual(
            calls[-2:],
            [
                (HERE / 'audio.py').resolve(),
                (HERE / 'audio-dapm.py').resolve(),
            ],
        )
        self.assertFalse(
            any('changxing60' in path.parts for path in calls),
            'formal NX302J preparation still imports donor audio hooks',
        )

    def test_local_codec_matches_donor_and_aw_hook_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-patch-equiv-') as folder:
            base = Path(folder)
            legacy_root = base / 'legacy'
            local_root = base / 'local'
            for kernel in (legacy_root, local_root):
                codec = kernel / LOCAL_AUDIO['RELATIVE']
                hook = kernel / LOCAL_DAPM['RELATIVE']
                codec.parent.mkdir(parents=True)
                hook.parent.mkdir(parents=True)
                codec.write_bytes(CODEC_STUB.encode('utf-8'))
                hook.write_bytes(HOOK_STUB.encode('utf-8'))

            LEGACY_AUDIO['apply'](legacy_root)
            self.assertTrue(LOCAL_AUDIO['apply'](local_root))
            self.assertTrue(LOCAL_DAPM['apply'](local_root))

            legacy_codec = normalized(
                (legacy_root / LOCAL_AUDIO['RELATIVE']).read_text(encoding='utf-8'))
            local_codec_path = local_root / LOCAL_AUDIO['RELATIVE']
            local_hook_path = local_root / LOCAL_DAPM['RELATIVE']
            local_codec = normalized(local_codec_path.read_text(encoding='utf-8'))
            local_hook = normalized(local_hook_path.read_text(encoding='utf-8'))

            self.assertEqual(
                local_codec.replace(LOCAL_AUDIO['MARKER'], LEGACY_AUDIO_MARKER),
                legacy_codec,
            )
            self.assertIn('hook_general_spk_for_aw87xxx', local_hook)
            self.assertIn('extral_iic_pa_en == 2', local_hook)
            self.assertIn('aw87xxx_show_current_profile(0)', local_hook)
            self.assertIn('return ret < 0 ? ret : HOOK_OK;', local_hook)

            snapshot = (
                local_codec_path.read_bytes(),
                local_hook_path.read_bytes(),
            )
            self.assertFalse(LOCAL_AUDIO['apply'](local_root))
            self.assertFalse(LOCAL_DAPM['apply'](local_root))
            self.assertEqual(
                snapshot,
                (
                    local_codec_path.read_bytes(),
                    local_hook_path.read_bytes(),
                ),
            )

            self.assertFalse(LOCAL_AUDIO['apply'](legacy_root))

    def test_candidate8_compiled_artifacts_match_local_patch_contract(self):
        modules_tar = (
            PROJECT / 'artifacts/nx-display/native/lts2/candidate8/modules.tar')
        if not modules_tar.is_file():
            self.skipTest('candidate8 modules.tar is absent')
        sound = runpy.run_path(str(HERE / 'sound-lts.py'))
        release = '6.18.54-nx302j-lts3'
        records, ordered, resolved = sound['resolve_modules'](
            modules_tar, release=release)
        self.assertEqual(resolved, release)
        compiled = sound['validate_compiled_audio'](records, ordered)
        self.assertEqual(compiled['closure_modules'], 26)

        codec = records[sound['normalize_name']('snd-soc-sprd-codec-ump9620')]
        codec_imports, codec_defined = sound['module_symbols'](codec.data)
        self.assertIn('aw87xxx_add_codec_controls', codec_imports)
        self.assertIn('sprd_codec_soc_probe', codec_defined)
        self.assertIn(
            sound['normalize_name']('snd-soc-sprd-pa-aw87xxx'),
            {sound['normalize_name'](item) for item in codec.depends},
        )

        card = records[sound['normalize_name']('snd-soc-sprd-card')]
        card_imports, card_defined = sound['module_symbols'](card.data)
        self.assertIn('aw87xxx_show_current_profile', card_imports)
        self.assertIn('aw87xxx_set_profile', card_imports)
        self.assertIn('extral_iic_pa_en', card_defined)
        self.assertIn('hook_general_spk', card_defined)
        self.assertIn(b'Music', card.data)
        self.assertIn(b'Off', card.data)

        pa = records[sound['normalize_name']('snd-soc-sprd-pa-aw87xxx')]
        _, pa_defined = sound['module_symbols'](pa.data)
        for name in (
                'aw87xxx_add_codec_controls',
                'aw87xxx_show_current_profile',
                'aw87xxx_set_profile'):
            self.assertIn(name, pa_defined)
            self.assertIn('__ksymtab_' + name, pa_defined)


if __name__ == '__main__':
    unittest.main()
