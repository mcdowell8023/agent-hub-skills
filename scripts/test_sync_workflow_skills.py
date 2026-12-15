import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

MODULE = Path(__file__).with_name("sync-workflow-skills.py")
spec = importlib.util.spec_from_file_location("sync_workflows", MODULE)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def manifest_for(base, names=None, install_targets="workflow", wrong_group=None):
    names = names or sync.NAMES
    return {"skills": [{"name": name, "source_repo": "r",
                        "install_targets": wrong_group if name == wrong_group else install_targets}
                       for name in names],
            "install_targets": {name: str(base/name) for name in ("common", "present", "absent")},
            "target_sets": {"workflow": ["common"]},
            "workflow_optional_targets": ["present", "absent"]}


class ManifestScope(unittest.TestCase):
    def test_preserves_master_and_scopes_to_installed_extras(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base/"common").mkdir()
            (base/"present").mkdir()
            manifest = manifest_for(base)
            manifest["skills"].append({"name": "unrelated", "source_repo": "r",
                                       "install_targets": "all"})
            projected=sync.project(manifest)
            self.assertEqual([s["name"] for s in projected["skills"]], list(sync.NAMES))
            self.assertEqual(projected["target_sets"]["workflow"],["common","present"])
            self.assertEqual(manifest["target_sets"]["workflow"],["common"])
            self.assertEqual(len(manifest["skills"]),len(sync.NAMES)+1)

    def test_missing_declaration_is_an_error(self):
        with self.assertRaises(ValueError):
            sync.project({"skills":[],"install_targets":{},"target_sets":{"workflow":[]}})

    def test_roster_covers_the_four_workflow_skills(self):
        self.assertEqual(sync.NAMES,("rift-dispatch","rift-team","rift-integration-qa","rift-unattended"))

    def test_missing_qa_declaration_is_an_error(self):
        with tempfile.TemporaryDirectory() as temp:
            names=[n for n in sync.NAMES if n!="rift-integration-qa"]
            with self.assertRaises(ValueError) as ctx:
                sync.project(manifest_for(Path(temp),names))
            self.assertIn("rift-integration-qa",str(ctx.exception))

    def test_wrong_target_group_is_an_error(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError) as ctx:
                sync.project(manifest_for(Path(temp),wrong_group="rift-integration-qa"))
            self.assertIn("rift-integration-qa",str(ctx.exception))

    def test_optional_host_directory_is_added_only_when_present(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            (base/"present").mkdir()
            projected=sync.project(manifest_for(base))
            self.assertEqual(projected["target_sets"]["workflow"],["common","present"])


class PinnedSource(unittest.TestCase):
    """The candidate commit must carry <name>/SKILL.md, not only the old checkout."""

    def _repo(self, base, layout):
        repo=base/"repo"
        repo.mkdir()
        subprocess.check_call(["git","init","-q",str(repo)])
        subprocess.check_call(["git","-C",str(repo),"config","user.email","t@example.invalid"])
        subprocess.check_call(["git","-C",str(repo),"config","user.name","t"])
        (repo/"README.md").write_text("x\n")
        for name, files in layout.items():
            (repo/name).mkdir()
            for filename in files:
                (repo/name/filename).write_text("x\n")
        subprocess.check_call(["git","-C",str(repo),"add","-A"])
        subprocess.check_call(["git","-C",str(repo),"commit","-q","-m","skills"])
        return repo, subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip()

    def test_commit_with_skill_md_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            repo,pin=self._repo(Path(temp),{"rift-integration-qa":["SKILL.md"]})
            self.assertTrue(sync.has_skill_source(repo,pin,"rift-integration-qa"))

    def test_commit_with_only_an_empty_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            repo,pin=self._repo(Path(temp),{"rift-integration-qa":[]})
            self.assertFalse(sync.has_skill_source(repo,pin,"rift-integration-qa"))

    def test_commit_without_skill_md_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            repo,pin=self._repo(Path(temp),{"rift-integration-qa":["notes.md"]})
            self.assertFalse(sync.has_skill_source(repo,pin,"rift-integration-qa"))

    def test_commit_without_the_skill_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            repo,pin=self._repo(Path(temp),{"rift-dispatch":["SKILL.md"]})
            self.assertFalse(sync.has_skill_source(repo,pin,"rift-integration-qa"))
