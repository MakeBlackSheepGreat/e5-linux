"""Offline coverage for NX302J modem loader device permissions."""
from pathlib import Path
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
STAGE = runpy.run_path(str(HERE / 'stage.py'))


class StageModemNodePerms(unittest.TestCase):
    def test_adds_loader_nodes_once_before_exit(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-node-perms-') as folder:
            root = Path(folder)
            path = root / 'opt/e5/node-perms.sh'
            path.parent.mkdir(parents=True)
            path.write_text('#!/bin/sh\n# fixture\nexit 0\n', encoding='utf-8')
            self.assertTrue(STAGE['stage_modem_node_perms'](root))
            first = path.read_text(encoding='utf-8')
            self.assertIn('/dev/modem /dev/pmsys /dev/chsys /dev/phycp /dev/cp_dump',
                          first)
            self.assertIn('chown 1000:1000', first)
            self.assertIn('chmod 0660', first)
            self.assertTrue(first.rstrip().endswith('exit 0'))
            self.assertFalse(STAGE['stage_modem_node_perms'](root))
            self.assertEqual(path.read_text(encoding='utf-8'), first)


if __name__ == '__main__':
    unittest.main()
