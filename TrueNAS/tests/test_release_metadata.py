"""Guard against filename-only releases with stale application/package versions."""
from pathlib import Path
import tomllib
import unittest
from plexconfigcontrol import APP_VERSION, __version__

ROOT = Path(__file__).resolve().parents[1]


class ReleaseMetadataTests(unittest.TestCase):
    def test_truenas_application_and_panel_metadata_match_release(self):
        self.assertEqual(__version__, '1.6.7rc2')
        self.assertEqual(APP_VERSION, '1.6.7-rc.2')
        self.assertEqual(tomllib.loads((ROOT/'pyproject.toml').read_text(encoding="utf-8"))['project']['version'], __version__)
        settings = (ROOT/'plexconfigcontrol/static/settings-view.mjs').read_text(encoding="utf-8")
        self.assertIn("'[data-version]':'1.6.7 Preview 2'", settings)
        for guide in ('Install Manual.md','Instrukcja Instalacji.md'):
            self.assertIn('PlexConfigControl 1.6.7 TrueNAS Scale Preview 2',
                          (ROOT/guide).read_text(encoding='utf-8').splitlines()[0])
