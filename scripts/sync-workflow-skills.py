#!/usr/bin/env python3
"""Fast-forward the four workflow skills to manifest pins, then run rift-skillmgr."""
import argparse
import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

NAMES = ("rift-dispatch", "rift-team", "rift-integration-qa", "rift-unattended")
WORKFLOW_TARGET_SET = "workflow"


def project(manifest):
    scoped = copy.deepcopy(manifest)
    by_name = {skill["name"]: skill for skill in scoped["skills"]}
    missing = [name for name in NAMES if name not in by_name]
    if missing:
        raise ValueError("Missing required workflow skill in manifest: " + ", ".join(missing))
    for name in NAMES:
        if by_name[name].get("install_targets") != WORKFLOW_TARGET_SET:
            raise ValueError("Workflow skill must use the workflow target group: " + name)
    scoped["skills"] = [by_name[name] for name in NAMES]
    targets = scoped["target_sets"]["workflow"]
    for runtime in scoped.get("workflow_optional_targets", []):
        directory = Path(scoped["install_targets"][runtime]).expanduser()
        if runtime not in targets and directory.is_dir():
            targets.append(runtime)
    return scoped


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def has_skill_source(repo, pin, name):
    """Check that <name>/SKILL.md exists in the candidate commit, not just on disk."""
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", pin + ":" + name + "/SKILL.md"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path.home()/"AgentWorkspace/scripts/rift-skillmgr/manifest.json")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    manager = args.manifest.with_name("rift-skillmgr.py")
    scoped = project(json.loads(args.manifest.read_bytes()))
    updates = {}
    for skill in scoped["skills"]:
        source = scoped["source_repos"][skill["source_repo"]]
        repo = Path(source["path"]).expanduser()
        pin = skill.get("pinned_commit") or ""
        branch = source.get("branch") or ""
        if not branch or not re.fullmatch("[0-9a-f]{40}", pin):
            raise ValueError("Missing branch or full commit pin for " + skill["name"])
        if repo in updates:
            if updates[repo] != (branch, pin):
                raise ValueError("Conflicting pins for one checkout")
            continue
        if git(repo, "branch", "--show-current") != branch or git(repo, "status", "--porcelain"):
            raise ValueError("Unexpected branch or modified checkout: " + str(repo))
        ref = "refs/heads/" + branch
        if git(repo, "ls-remote", "--heads", args.remote, ref).split()[:1] != [pin]:
            raise ValueError("Manifest pin differs from remote branch: " + ref)
        updates[repo] = (branch, pin)
    if args.execute:
        for repo, (branch, pin) in updates.items():
            git(repo, "fetch", args.remote, "refs/heads/" + branch)
            if git(repo, "rev-parse", "FETCH_HEAD") != pin:
                raise ValueError("Branch moved during sync: " + branch)
            git(repo, "merge-base", "--is-ancestor", "HEAD", pin)
        for skill in scoped["skills"]:
            source = scoped["source_repos"][skill["source_repo"]]
            repo = Path(source["path"]).expanduser()
            pin = skill["pinned_commit"]
            if not has_skill_source(repo, pin, skill["name"]):
                raise ValueError("Pinned revision lacks skill source: " + skill["name"])
        for repo, (_, pin) in updates.items():
            git(repo, "merge", "--ff-only", pin)
    with tempfile.TemporaryDirectory() as tmp:
        projected = Path(tmp)/"manifest.json"
        projected.write_text(json.dumps(scoped))
        cmd = [sys.executable, str(manager), "--manifest", str(projected)]
        subprocess.run([*cmd, "apply"], check=True)
        if args.execute:
            subprocess.run([*cmd, "apply", "--execute"], check=True)
    if args.execute:
        for skill in scoped["skills"]:
            source = scoped["source_repos"][skill["source_repo"]]
            repo = Path(source["path"]).expanduser()
            names = scoped["target_sets"]["workflow"]
            if git(repo, "rev-parse", "HEAD") != skill["pinned_commit"] or git(repo, "status", "--porcelain", "--", skill["name"]):
                raise ValueError("Installed revision differs from the manifest pin: " + skill["name"])
            for rt in names:
                installed = Path(scoped["install_targets"][rt]).expanduser()/skill["name"]
                if not installed.is_symlink() or installed.resolve() != (repo/skill["name"]).resolve():
                    raise ValueError("Workflow link failed verification: " + str(installed))
            print(skill["name"], git(repo, "rev-parse", "HEAD"), "verified targets", len(names))
        subprocess.run([sys.executable, str(manager), "--manifest", str(args.manifest), "status", "--record"],
                       check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
