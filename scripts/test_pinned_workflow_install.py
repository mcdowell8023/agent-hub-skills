import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
PINNED = ("rift-dispatch", "rift-team", "rift-integration-qa")


class PinnedInstall(unittest.TestCase):
    def test_generic_install_leaves_pinned_workflow_with_its_registered_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'repo'
            (source/'scripts').mkdir(parents=True)
            installer = source/'scripts/install-links.sh'
            shutil.copy2(REPO/'scripts/install-links.sh', installer)
            for name in (*PINNED, 'unmanaged-local-skill'):
                (source/name).mkdir()
                (source/name/'SKILL.md').touch()
            pinned = root/'pinned'
            for name in PINNED:
                (pinned/name).mkdir(parents=True)
                (pinned/name/'SKILL.md').touch()
            home = root/'home'
            (home/'.agents/skills').mkdir(parents=True)
            for name in PINNED:
                (home/'.agents/skills'/name).symlink_to(pinned/name)
            manifest = home/'AgentWorkspace/scripts/rift-skillmgr/manifest.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({
                "skills":[{"name":name,"source_repo":"live","pinned_commit":"a"*40} for name in PINNED],
                "source_repos":{"live":{"path":str(pinned)}}}))
            env = dict(os.environ, HOME=str(home))
            for _ in range(2):
                result = subprocess.run(['bash',str(installer)], env=env,
                                        capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
            for name in PINNED:
                self.assertTrue((home/'.agents/skills'/name).samefile(pinned/name))
            self.assertTrue((home/'.agents/skills/unmanaged-local-skill').samefile(source/'unmanaged-local-skill'))
