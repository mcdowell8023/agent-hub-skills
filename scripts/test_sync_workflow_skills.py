import importlib.util
from pathlib import Path
import tempfile
import unittest

MODULE = Path(__file__).with_name("sync-workflow-skills.py")
spec = importlib.util.spec_from_file_location("sync_workflows", MODULE)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

class ManifestScope(unittest.TestCase):
    def test_preserves_master_and_scopes_to_installed_extras(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base/"common").mkdir()
            (base/"present").mkdir()
            manifest = {"skills":[{"name":name,"source_repo":"r","install_targets":"workflow"} for name in (*sync.NAMES,"unrelated")],
                        "install_targets":{name:str(base/name) for name in ("common","present","absent")},
                        "target_sets":{"workflow":["common"]},"workflow_optional_targets":["present","absent"]}
            projected=sync.project(manifest)
            self.assertEqual([s["name"] for s in projected["skills"]], list(sync.NAMES))
            self.assertEqual(projected["target_sets"]["workflow"],["common","present"])
            self.assertEqual(manifest["target_sets"]["workflow"],["common"])
            self.assertEqual(len(manifest["skills"]),4)

    def test_missing_declaration_is_an_error(self):
        with self.assertRaises(ValueError):
            sync.project({"skills":[],"install_targets":{},"target_sets":{"workflow":[]}})
