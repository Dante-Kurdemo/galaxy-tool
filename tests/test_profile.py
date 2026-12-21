import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from galaxy.collect import Monitor
from galaxy.config import load_config
from galaxy.dashboard import Dashboard


class ProfileTests(unittest.TestCase):
    def config(self, contents):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d)/"config.toml"
            config.write_text(contents)
            return load_config(config, mode="off")

    def header(self, cfg):
        frame = Dashboard(cfg).draw(120,40,Monitor(cfg).snapshot(),0)
        return "".join(c for c, style in frame.rows[0])

    def test_title(self):
        with patch.dict(os.environ,clear=True):
            self.assertNotIn(" / ",self.header(self.config("")))
            self.assertIn(" / test",self.header(self.config('title="test"')))
            os.environ["GALAXY_TITLE"]="override"
            self.assertIn(" / override",self.header(self.config('title="test"')))
            os.environ["GALAXY_TITLE"]=""
            self.assertNotIn(" / ",self.header(self.config('title="test"')))

    def test_adapter_profile(self):
        cfg=self.config('[panel]\nenabled=true\nsession_env="GALAXY_LOCAL_SESSION"\npublic_health_path="adapter/health"\nsubject_field="resource"\n[[service]]\nname="probe"\nurl="http://127.0.0.1"')
        self.assertTrue(cfg.panel)
        self.assertEqual(cfg.session_env,"GALAXY_LOCAL_SESSION")
        self.assertEqual(cfg.public_health_path,"/adapter/health")
        self.assertEqual(cfg.endpoints[0].subject_field,"resource")
        with self.assertRaises(ValueError):
            self.config('[panel]\npublic_health_path="//outside"')
