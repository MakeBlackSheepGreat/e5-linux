"""Offline source-coverage tests for NX302J's AW87xxx codec controls."""
from pathlib import Path
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
AUDIO = runpy.run_path(str(HERE / 'audio.py'))


def codec_stub():
    return (
        'static int sprd_codec_soc_probe(struct snd_soc_component *codec)\n'
        '{\n\tint ret;\n\treturn 0;\n}\n/* power down chip */\n'
        'UNCHANGED\n'
    )


class CodecControlPatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='nx302j-codec-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / AUDIO['RELATIVE']
        self.path.parent.mkdir(parents=True)

    def test_real_probe_registration_is_idempotent_and_preserves_other_code(self):
        self.path.write_bytes(codec_stub().encode('utf-8'))
        self.assertTrue(AUDIO['apply'](self.root))
        first = self.path.read_bytes()
        text = first.decode('utf-8')
        self.assertIn(AUDIO['MARKER'], text)
        self.assertEqual(text.count(AUDIO['DECLARATION']), 1)
        self.assertEqual(text.count(AUDIO['CALL']), 1)
        self.assertIn('if (ret < 0)\n\t\treturn ret;', text)
        self.assertTrue(text.endswith('/* power down chip */\nUNCHANGED\n'))
        facts = AUDIO['validate_source'](text)
        self.assertTrue(facts['covered'])
        self.assertFalse(AUDIO['apply'](self.root))
        self.assertEqual(self.path.read_bytes(), first)

    def test_legacy_cx60_marker_is_accepted_without_duplicate_registration(self):
        self.path.write_bytes(codec_stub().encode('utf-8'))
        AUDIO['apply'](self.root)
        legacy = self.path.read_text(encoding='utf-8').replace(
            AUDIO['MARKER'], AUDIO['LEGACY_MARKERS'][0])
        self.path.write_bytes(legacy.encode('utf-8'))
        before = self.path.read_bytes()
        self.assertFalse(AUDIO['apply'](self.root))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(AUDIO['validate_source'](legacy)['legacy_marker'])
        self.assertEqual(legacy.count(AUDIO['CALL']), 1)

    def test_missing_or_ambiguous_anchor_and_partial_marker_are_rejected(self):
        self.path.write_text('no probe here\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Unexpected UMP9620 codec probe'):
            AUDIO['apply'](self.root)

        probe = AUDIO['PROBE_ANCHOR']
        self.path.write_text(
            probe + '\n{\n\tint ret;\n\treturn 0;\n}\n/* power down chip */\n' +
            probe + '\n{\n\treturn 0;\n}\n/* power down chip */\n',
            encoding='utf-8',
        )
        with self.assertRaisesRegex(ValueError, 'Unexpected UMP9620 codec probe'):
            AUDIO['apply'](self.root)

        self.path.write_text(
            AUDIO['MARKER'] + '\n' + codec_stub(), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Invalid NX302J codec control'):
            AUDIO['apply'](self.root)


if __name__ == '__main__':
    unittest.main()
