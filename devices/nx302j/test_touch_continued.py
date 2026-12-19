import runpy
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
TOUCH = runpy.run_path(str(HERE / 'touch-lts.py'))

DELAY = '\t\tusleep_range(100, 150);\n'
ANCHOR = (
    '\t\tretval = ovt_tcm_read(tcm_hcd,\n'
    '\t\t\t\ttcm_hcd->temp.buf,\n'
    '\t\t\t\txfer_length + 2);'
)
SOURCE = '''\
static int ovt_tcm_continued_read(struct tcm_hcd *tcm_hcd)
{
\tint retval;

\tif (xfer_length) {
''' + ANCHOR + '''
\t}

\treturn retval;
}

static int ovt_tcm_other_read(struct tcm_hcd *tcm_hcd)
{
\tretval = ovt_tcm_read(tcm_hcd,
\t\t\ttcm_hcd->temp.buf,
\t\t\txfer_length + 2);
\treturn retval;
}
'''


class TestTouchContinuedRead(unittest.TestCase):
    def test_delay_is_inserted_once_before_the_continued_read(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_core.c'
            path.write_text(SOURCE, encoding='utf-8')

            TOUCH['pace_continued_read'](tree)

            patched = path.read_text(encoding='utf-8')
            self.assertEqual(patched, SOURCE.replace(ANCHOR, DELAY + ANCHOR, 1))
            self.assertEqual(patched.count(DELAY), 1)
            self.assertIn(DELAY + ANCHOR, patched)
            self.assertEqual(patched.split('ovt_tcm_other_read(', 1)[1],
                             SOURCE.split('ovt_tcm_other_read(', 1)[1])

    def test_patch_is_idempotent(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_core.c'
            path.write_text(SOURCE, encoding='utf-8')

            TOUCH['pace_continued_read'](tree)
            once = path.read_text(encoding='utf-8')
            TOUCH['pace_continued_read'](tree)

            self.assertEqual(path.read_text(encoding='utf-8'), once)
            self.assertEqual(once.count(DELAY), 1)

    def test_invalid_anchor_is_rejected_without_changes(self):
        cases = {
            'missing anchor': SOURCE.replace(ANCHOR, '\t\tretval = 0;', 1),
            'duplicate anchor': SOURCE.replace(ANCHOR, ANCHOR + '\n' + ANCHOR, 1),
            'changed read length': SOURCE.replace(
                ANCHOR, ANCHOR.replace('xfer_length + 2', 'xfer_length + 1'), 1
            ),
        }
        for name, source in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as work:
                tree = Path(work)
                path = tree / 'omnivision_tcm_core.c'
                path.write_text(source, encoding='utf-8')

                with self.assertRaisesRegex(ValueError, 'unexpected TD4160 continued read'):
                    TOUCH['pace_continued_read'](tree)

                self.assertEqual(path.read_text(encoding='utf-8'), source)


if __name__ == '__main__':
    unittest.main()
