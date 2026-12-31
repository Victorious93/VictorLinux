"""VictorCLI in the Debian edition: pinned release .deb (hook 0280) and the wrappers that point it at the built-in runtime.

Host-side only: no VictorCLI binary, no VM. vm_test.py and install_auto_vm.py run `victor --version` in the image.
"""
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
EDITION = os.path.dirname(HERE)
INC = os.path.join(EDITION, "config", "includes.chroot_after_packages")
HOOK = os.path.join(EDITION, "config", "hooks", "live", "0280-victorcli.hook.chroot")
PORT_HELPER = os.path.join(INC, "usr", "local", "lib", "victorlinux", "victorcli-port")


def versions():
    out = {}
    with open(os.path.join(EDITION, "versions.env")) as f:
        for line in f:
            m = re.match(r"^([A-Z0-9_]+)=(\S*)", line)
            if m:
                out[m.group(1)] = m.group(2)
    return out


class Pins(unittest.TestCase):
    def test_versions_env_pins_a_release_not_a_ci_download(self):
        v = versions()
        self.assertEqual(v["VICTORCLI_REPO"], "https://github.com/Victorious93/VictorCLI")
        self.assertRegex(v["VICTORCLI_VERSION"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(v["VICTORCLI_TAG"], "v" + v["VICTORCLI_VERSION"])
        self.assertRegex(v["VICTORCLI_DEB_SHA256_AMD64"], r"^[0-9a-f]{64}$")

    def test_build_checks_the_checksum_and_installs_with_the_packages(self):
        """The .deb goes in config/packages.chroot (installed with victorlinux-core, kept by the installer), never via a hook."""
        with open(os.path.join(EDITION, "build.sh")) as f:
            build = f.read()
        self.assertIn('vcli="config/packages.chroot/victor-cli_${VICTORCLI_VERSION}_amd64.deb"', build)
        self.assertIn("releases/download/$VICTORCLI_TAG/victor-cli_${VICTORCLI_VERSION}_amd64.deb", build)
        self.assertIn("--proto '=https'", build[build.index('vcli="'):])
        self.assertIn('[ "$got" = "$VICTORCLI_DEB_SHA256_AMD64" ]', build)
        self.assertLess(build.index('vcli="'), build.index("lb build") if "lb build" in build else len(build))
        with open(HOOK) as f:
            hook = f.read()
        self.assertTrue(os.stat(HOOK).st_mode & stat.S_IXUSR)
        self.assertNotIn("curl", hook)
        self.assertNotIn("apt-get install", hook)
        self.assertIn("dpkg-query -W", hook)
        r = subprocess.run(["bash", "-n", HOOK], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hook_runs_after_the_config_hook(self):
        names = sorted(os.listdir(os.path.dirname(HOOK)))
        self.assertLess(names.index("0200-victor-config.hook.chroot"), names.index("0280-victorcli.hook.chroot"))
        self.assertLess(names.index("0280-victorcli.hook.chroot"), names.index("9999-cleanup.hook.chroot"))


class PortHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.settings = os.path.join(self.run_dir, "data", "settings")
        os.makedirs(self.settings)
        os.symlink(os.path.join(self.run_dir, "data"), os.path.join(self.run_dir, "root"))

    def tearDown(self):
        self.tmp.cleanup()

    def port(self, saved=None, run_dir=None):
        if saved is not None:
            with open(os.path.join(self.settings, "llama.json"), "w") as f:
                json.dump(saved, f)
        env = dict(os.environ, VICTOR_RUN=run_dir or self.run_dir)
        return subprocess.run(["python3", "-I", PORT_HELPER], capture_output=True, text=True, env=env, timeout=30)

    def test_default_is_the_loopback_gateway_port(self):
        r = self.port()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "8080"), r.stderr)

    def test_no_data_drive_still_gives_the_default(self):
        r = self.port(run_dir=os.path.join(self.tmp.name, "missing"))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "8080"), r.stderr)

    def test_owner_chosen_local_port(self):
        r = self.port({"port": 9123})
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "9123"), r.stderr)

    def test_remote_access_is_refused_with_a_reason(self):
        for saved in ({"remote": {"enabled": True}}, {"bind": "192.168.1.20"}, {"bind": "0.0.0.0"}):
            r = self.port(saved)
            self.assertEqual(r.returncode, 1, saved)
            self.assertEqual(r.stdout, "")
            self.assertIn("remote access is on", r.stderr)

    def test_broken_settings_fall_back_quietly(self):
        r = self.port({"port": "not-a-number"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")


class Wrappers(unittest.TestCase):
    def run_wrapper(self, name, env_port=None, helper_out="8080", helper_rc=0):
        with open(os.path.join(INC, "usr", "local", "bin", name)) as f:
            text = f.read()
        self.assertIn("exec /usr/bin/%s \"$@\"" % name, text)
        with tempfile.TemporaryDirectory() as d:
            real = os.path.join(d, "real")
            helper = os.path.join(d, "helper")
            with open(real, "w") as f:
                f.write('#!/bin/sh\necho "port=${VICTOR_PORT:-unset} args=$*"\n')
            with open(helper, "w") as f:
                f.write("#!/bin/sh\necho %s\nexit %d\n" % (helper_out, helper_rc))
            os.chmod(real, 0o755)
            os.chmod(helper, 0o755)
            script = os.path.join(d, name)
            with open(script, "w") as f:
                f.write(text.replace("/usr/bin/" + name, real).replace("/usr/local/lib/victorlinux/victorcli-port", helper))
            env = {k: v for k, v in os.environ.items() if k != "VICTOR_PORT"}
            if env_port is not None:
                env["VICTOR_PORT"] = env_port
            return subprocess.run(["sh", script, "--no-stream", "hi there"], capture_output=True, text=True, env=env).stdout

    def test_both_wrappers_set_the_runtime_port(self):
        for name in ("victor", "vl"):
            self.assertEqual(self.run_wrapper(name).strip(), "port=8080 args=--no-stream hi there")

    def test_user_choice_of_port_wins(self):
        self.assertEqual(self.run_wrapper("victor", env_port="11434").strip(), "port=11434 args=--no-stream hi there")

    def test_helper_failure_leaves_victorcli_default(self):
        self.assertEqual(self.run_wrapper("victor", helper_out="", helper_rc=1).strip(), "port=unset args=--no-stream hi there")

    def test_wrappers_are_executable_shell(self):
        for name in ("victor", "vl"):
            path = os.path.join(INC, "usr", "local", "bin", name)
            self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR, name)
            self.assertEqual(subprocess.run(["sh", "-n", path]).returncode, 0, name)


if __name__ == "__main__":
    unittest.main()
