"""Offline checks for external info-screen settings changes."""

from pathlib import Path
import runpy
import unittest


TOP = Path(__file__).resolve().parents[4]
stage = runpy.run_path(
    str(TOP / 'devices/common/infoscreen/stage.py')
)


class DynamicSettingsTests(unittest.TestCase):
    def test_language_sync_rerenders_open_settings_page(self):
        app = stage['sources']()['www/app.js']
        anchor = '\t\t\t\tif (nextLang !== lang) {'
        start = app.index(anchor)
        end = app.index('\t\t\t\t}', start) + len('\t\t\t\t}')
        block = app[start:end]
        self.assertIn('lang = nextLang;', block)
        self.assertIn('applyLang();', block)
        self.assertIn('if (page === P.settings) stRender();', block)

    def test_external_brightness_and_idle_are_reconciled_without_restart(self):
        app = stage['sources']()['www/app.js']
        self.assertIn('const nextBrightness = +st.screen.brightness;', app)
        self.assertIn('if (previous.screen?.idle !== st.screen.idle && !blank)', app)
        self.assertIn('request = on ? { level: 0 } : { level, restore: true };', app)
        self.assertIn(
            'if (previous && Object.keys(st.screen).some((key) =>',
            app,
        )
        self.assertIn('stRefreshVisible();', app)


if __name__ == '__main__':
    unittest.main()
