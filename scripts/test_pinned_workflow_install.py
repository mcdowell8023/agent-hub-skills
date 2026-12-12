import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PinnedInstall(unittest.TestCase):
    def test_generic_install_leaves_pinned_workflow_with_its_registered_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'repo'
            (source/'scripts').mkdir(parents=True)
            installer = source/'scripts/install-links.sh'
            shutil.copy2(Path(__file__).with_name('install-links.sh'), installer)
            for name in ('rift-dispatch', 'unmanaged-local-skill'):
                (source/name).mkdir()
                (source/name/'SKILL.md').touch()
            pinned = root/'pinned'
            (pinned/'rift-dispatch').mkdir(parents=True)
            (pinned/'rift-dispatch/SKILL.md').touch()
            home = root/'home'
            (home/'.agents/skills').mkdir(parents=True)
            link = home/'.agents/skills/rift-dispatch'
            link.symlink_to(pinned/'rift-dispatch')
            manifest = home/'AgentWorkspace/scripts/rift-skillmgr/manifest.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({
                "skills":[{"name":"rift-dispatch","source_repo":"live","pinned_commit":"a"*40}],
                "source_repos":{"live":{"path":str(pinned)}}}))
            result = subprocess.run(['bash',str(installer)], env=dict(os.environ,HOME=str(home)),
                                    capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(link.resolve(),pinned/'rift-dispatch')
            self.assertEqual((home/'.agents/skills/unmanaged-local-skill').resolve(),source/'unmanaged-local-skill')
