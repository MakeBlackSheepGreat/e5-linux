import runpy
import tempfile
import unittest
from pathlib import Path


class TouchStage(unittest.TestCase):
    def test_board_and_order(self):
        stage = runpy.run_path(str(Path(__file__).with_name('stage.py')))['stage_touch']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'etc/e5/device-profile'
            profile.parent.mkdir(parents=True)
            output = root / 'etc/modules.d/42-nx302j-touch'
            profile.write_text('changxing60')
            with self.assertRaises(ValueError):
                stage(root)
            self.assertFalse(output.exists())
            profile.write_text('nx302j')
            for _ in range(2):
                stage(root)
                self.assertEqual(output.read_text().splitlines(), ['spi-sprd', 'nx302j_ovt'])
