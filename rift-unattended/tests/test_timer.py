import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install-timer.sh"
TIMER = "rift-unattended.timer"
SERVICE = "rift-unattended.service"


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux")
class TimerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home with spaces"
        self.config = self.home / "config with spaces"
        self.units = self.config / "systemd" / "user"
        self.skill = self.root / r'skill "50%" $draft \ with spaces'
        self.install_dir = self.skill / "scripts"
        self.install_dir.mkdir(parents=True)
        (self.install_dir / "watch.py").write_text("# Example watch entry point\n")
        self.installer = self.install_dir / INSTALLER.name
        if INSTALLER.exists():
            shutil.copyfile(INSTALLER, self.installer)

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.volta_bin = self.home / ".volta" / "bin"
        self.volta_bin.mkdir(parents=True)
        (self.volta_bin / "paseo").write_text("#!/bin/sh\nexit 0\n")
        (self.volta_bin / "paseo").chmod(0o755)
        self.log = self.root / "systemctl.log"
        fake = bin_dir / "systemctl"
        fake.write_text(
            "#!/bin/bash\n"
            '[[ "$1" == --user ]] || exit 99\n'
            'shift\n'
            'printf "%s\\n" "$*" >> "$SYSTEMCTL_LOG"\n'
            'case "$1" in\n'
            '  show)\n'
            '    if [[ "$2" == --property=NextElapseUSecRealtime ]]; then\n'
            '      printf "%s\\n" "$FAKE_NEXT"\n'
            '    else\n'
            '      unit="${@: -1}"\n'
            '      fragment="$XDG_CONFIG_HOME/systemd/user/$unit"\n'
            '      if [[ -n "${FAKE_FOREIGN_UNIT:-}" && "$unit" == rift-unattended.timer ]]; then\n'
            '        fragment="$FAKE_FOREIGN_UNIT"\n'
            '      elif [[ ! -f "$fragment" ]]; then\n'
            '        fragment=""\n'
            '      fi\n'
            '      printf "FragmentPath=%s\\nDropInPaths=%s\\n" "$fragment" "${FAKE_DROPIN:-}"\n'
            '    fi ;;\n'
            '  daemon-reload) ;;\n'
            '  enable) [[ "$*" == "enable --now rift-unattended.timer" ]] || exit 99\n'
            '    touch "$SYSTEMCTL_STATE" ;;\n'
            '  disable) [[ "$*" == "disable --now rift-unattended.timer" ]] || exit 99\n'
            '    rm -f -- "$SYSTEMCTL_STATE" ;;\n'
            '  is-enabled|is-active) [[ "$2" == rift-unattended.timer ]] || exit 99\n'
            '    [[ -f "$SYSTEMCTL_STATE" ]] && printf "%s\\n" "${1#is-}" ;;\n'
            '  *) exit 99 ;;\n'
            'esac\n'
        )
        fake.chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "SYSTEMCTL_LOG": str(self.log),
            "SYSTEMCTL_STATE": str(self.root / "enabled"),
            "FAKE_NEXT": "Thu 2026-11-26 12:35:00 CST",
        }

    def run_installer(self, *args, success=True):
        result = subprocess.run(
            ["bash", str(self.installer), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def commands(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_dry_run_leaves_home_and_systemd_untouched(self):
        result = self.run_installer("--dry-run")
        self.assertIn(str(self.units / TIMER), result.stdout)
        self.assertIn("check --deliver", result.stdout)
        self.assertFalse(self.units.exists())
        self.assertEqual(self.commands(), [])

    def test_install_readback_and_idempotence(self):
        result = self.run_installer("--install")
        self.assertIn(self.env["FAKE_NEXT"], result.stdout)
        self.assertIn(f"is-enabled {TIMER}", self.commands())
        self.assertIn(f"is-active {TIMER}", self.commands())
        service = self.units / SERVICE
        original = service.stat()
        unit_text = service.read_text()
        expected_watch = str(self.root / r'skill \"50%%\" $$draft \\ with spaces' / "scripts" / "watch.py")
        self.assertIn(f'"{expected_watch}"', unit_text)
        self.assertIn(f'Environment="PATH={self.volta_bin}:', unit_text)
        self.assertIn("check --deliver", unit_text)
        self.assertIn("OnCalendar=*-*-* *:0/5:00", (self.units / TIMER).read_text())
        self.run_installer("--install")
        self.assertEqual(service.stat().st_ino, original.st_ino)
        self.assertEqual(self.commands().count(f"enable --now {TIMER}"), 1)

    def test_check_rejects_unset_next_trigger(self):
        self.run_installer("--install")
        for value in ("", "n/a", "0"):
            with self.subTest(value=value):
                self.env["FAKE_NEXT"] = value
                self.run_installer("--check", success=False)

    def test_stop_only_disables_owned_timer_and_keeps_units(self):
        self.run_installer("--install")
        self.run_installer("--stop")
        self.assertEqual(
            [cmd for cmd in self.commands() if cmd.startswith("disable")],
            [f"disable --now {TIMER}"],
        )
        self.assertTrue((self.units / SERVICE).is_file())
        self.assertTrue((self.units / TIMER).is_file())
        self.run_installer("--check", success=False)

    def test_declines_unit_file_directory_and_symlink_collisions(self):
        self.units.mkdir(parents=True)
        timer = self.units / TIMER
        timer.write_text("manually managed\n")
        self.run_installer("--install", success=False)
        self.run_installer("--stop", success=False)
        self.assertEqual(timer.read_text(), "manually managed\n")
        self.assertFalse((self.units / SERVICE).exists())

        timer.unlink()
        timer.mkdir()
        self.run_installer("--install", success=False)
        self.assertTrue(timer.is_dir())

        timer.rmdir()
        timer.symlink_to(self.root / "missing")
        self.run_installer("--install", success=False)
        self.assertTrue(timer.is_symlink())
        self.assertEqual(self.commands(), [])

    def test_foreign_effective_timer_and_dropins_are_preserved(self):
        for variable in ("FAKE_FOREIGN_UNIT", "FAKE_DROPIN"):
            with self.subTest(variable=variable):
                self.env[variable] = "/example/user-managed.conf"
                self.run_installer("--install", success=False)
                self.assertFalse((self.units / SERVICE).exists())
                self.assertFalse((self.units / TIMER).exists())
                self.assertNotIn(f"enable --now {TIMER}", self.commands())
                del self.env[variable]


if __name__ == "__main__":
    unittest.main()
