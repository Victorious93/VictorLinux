"""The opt-in systemd user unit for the Linux worker. Static checks of the file and of fleet/install.sh only:
nothing here starts systemd, a worker or a network connection, so it says nothing about a real service run.
The unit must pass --require-host-approval so a copied USB state directory cannot auto-start on another host."""
import configparser
import re
import unittest
from pathlib import Path

FLEET = Path(__file__).resolve().parents[1]
UNIT = FLEET / "systemd" / "user" / "victor-linux-worker.service"


def parse():
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string(UNIT.read_text())
    return cp


class WorkerUnitTest(unittest.TestCase):
    def test_runs_only_the_plain_read_only_worker(self):
        cmd = parse()["Service"]["ExecStart"].split()
        self.assertEqual(cmd, ["/usr/local/bin/victor-linux-worker", "run", "--require-host-approval"])

    def test_service_start_requires_per_machine_host_approval(self):
        cmd = parse()["Service"]["ExecStart"].split()
        self.assertIn("--require-host-approval", cmd)
        self.assertEqual(cmd[0], "/usr/local/bin/victor-linux-worker")
        self.assertEqual(cmd[1], "run")

    def test_no_privileged_or_broader_option_is_enabled_by_default(self):
        text = "\n".join(l for l in UNIT.read_text().splitlines() if not l.lstrip().startswith("#"))
        for forbidden in ("--accept-inputs", "--accept-outputs", "--workspace", "--model", "User=", "sudo", "AmbientCapabilities"):
            self.assertNotIn(forbidden, text)

    def test_does_not_restart_when_the_worker_refuses_to_continue(self):
        s = parse()["Service"]
        self.assertEqual(s["Restart"], "on-failure")
        self.assertEqual(s["RestartPreventExitStatus"], "2")  # exit 2 = not enrolled, revoked, pin mismatch, journal trouble

    def test_crash_loops_are_rate_limited(self):
        u = parse()["Unit"]
        self.assertGreaterEqual(int(u["StartLimitIntervalSec"]), 60)
        self.assertLessEqual(int(u["StartLimitBurst"]), 10)

    def test_hardening_and_private_files(self):
        s = parse()["Service"]
        self.assertEqual(s["UMask"], "0077")
        for key in ("NoNewPrivileges", "PrivateTmp", "RestrictSUIDSGID", "LockPersonality"):
            self.assertEqual(s[key], "yes", key)
        self.assertEqual(set(s["RestrictAddressFamilies"].split()), {"AF_INET", "AF_INET6", "AF_UNIX"})

    def test_only_a_user_unit_not_a_boot_target(self):
        self.assertEqual(parse()["Install"]["WantedBy"], "default.target")
        self.assertNotIn("multi-user.target", UNIT.read_text())

    def test_the_image_installer_never_ships_or_enables_it(self):
        install = (FLEET / "install.sh").read_text()
        self.assertNotIn("victor-linux-worker.service", install)
        self.assertIsNone(re.search(r"systemd/user", install))


if __name__ == "__main__":
    unittest.main()
