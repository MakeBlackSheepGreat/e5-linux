import runpy
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
TOUCH = runpy.run_path(str(HERE / 'touch-lts.py'))

OLD_DEFINE = '#define MIN_READ_LENGTH 9'
NEW_DEFINE = (
    '/* TD4160 ROM and application identification fit the 32-byte SPI FIFO. */\n'
    '#define MIN_READ_LENGTH (MESSAGE_HEADER_SIZE + sizeof(struct ovt_tcm_identification) + 1)'
)
ANCHORS = (
    'tcm_hcd->read_length = MIN_READ_LENGTH;',
    'total_length = MAX(total_length, MIN_READ_LENGTH);',
    'tcm_hcd->read_length + 1);',
)
SOURCE = '''\
#define MESSAGE_HEADER_SIZE 4
#define MIN_READ_LENGTH 9

static int read_message(struct tcm_hcd *tcm_hcd)
{
\ttcm_hcd->read_length = MIN_READ_LENGTH;
\ttotal_length = MAX(total_length, MIN_READ_LENGTH);
\tbuffer = alloc(tcm_hcd->read_length + 1);
\treturn 0;
}
'''


class TestTouchLTSIdentify(unittest.TestCase):
    def assert_patch_fails(self, source, message):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_core.c'
            path.write_text(source, encoding='utf-8')

            with self.assertRaisesRegex(ValueError, message):
                TOUCH['keep_identify_in_one_transfer'](tree)

            self.assertEqual(path.read_text(encoding='utf-8'), source)

    def test_identify_uses_minimum_frame_length_covering_header_report_and_terminator(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_core.c'
            path.write_text(SOURCE, encoding='utf-8')

            TOUCH['keep_identify_in_one_transfer'](tree)

            patched = path.read_text(encoding='utf-8')
            self.assertEqual(patched, SOURCE.replace(OLD_DEFINE, NEW_DEFINE, 1))
            self.assertEqual(patched.count('#define MIN_READ_LENGTH '), 1)
            self.assertNotIn(OLD_DEFINE, patched)
            for anchor in ANCHORS:
                self.assertEqual(patched.count(anchor), 1)

    def test_identify_patch_is_idempotent(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_core.c'
            path.write_text(SOURCE, encoding='utf-8')

            TOUCH['keep_identify_in_one_transfer'](tree)
            once = path.read_text(encoding='utf-8')
            TOUCH['keep_identify_in_one_transfer'](tree)

            self.assertEqual(path.read_text(encoding='utf-8'), once)
            self.assertEqual(once.count(NEW_DEFINE), 1)

    def test_missing_or_duplicate_anchors_fail_closed_without_changes(self):
        cases = {
            'missing define': SOURCE.replace(OLD_DEFINE + '\n', '', 1),
            'duplicate define': SOURCE.replace(
                OLD_DEFINE + '\n', OLD_DEFINE + '\n' + OLD_DEFINE + '\n', 1
            ),
        }
        for anchor in ANCHORS:
            cases['missing ' + anchor] = SOURCE.replace(anchor, '', 1)
            cases['duplicate ' + anchor] = SOURCE.replace(
                anchor, anchor + '\n' + anchor, 1
            )

        for name, source in cases.items():
            with self.subTest(name=name):
                self.assert_patch_fails(
                    source, 'unexpected predictive read or input allocation'
                )

    def test_unexpected_original_read_length_fails_closed_without_changes(self):
        source = SOURCE.replace(OLD_DEFINE, '#define MIN_READ_LENGTH 10', 1)
        self.assert_patch_fails(source, 'unexpected TD4160 read length')

    def test_patched_file_still_requires_unique_anchors(self):
        patched = SOURCE.replace(OLD_DEFINE, NEW_DEFINE, 1)
        cases = {
            'missing anchor': patched.replace(ANCHORS[0], '', 1),
            'duplicate anchor': patched.replace(
                ANCHORS[1], ANCHORS[1] + '\n' + ANCHORS[1], 1
            ),
        }

        for name, source in cases.items():
            with self.subTest(name=name):
                self.assert_patch_fails(
                    source, 'unexpected predictive read or input allocation'
                )


if __name__ == '__main__':
    unittest.main()
