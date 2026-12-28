"""Security switches (victorsecurity.py, victor-security-priv, victor-security, the Tk tab): host tests, no real system."""
import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
INC = BASE / "config" / "includes.chroot_after_packages"
LIB = INC / "usr" / "local" / "lib" / "victorlinux"
sys.path.insert(0, str(LIB))
import victorsecurity as vs  # noqa: E402



def make_hash(pw="correct horse"):
    r = subprocess.run(["openssl", "passwd", "-6", "-salt", "abcdefgh", "-stdin"], input=pw + "\n",
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


class FakeRunner:
    def __init__(self, unit="enabled", rc=0):
        self.calls, self.unit, self.rc = [], unit, rc

    def __call__(self, argv):
        self.calls.append(argv)
        out = self.unit + "\n" if argv[:2] == ["systemctl", "is-enabled"] else ""
        rc = 0 if argv[:2] == ["systemctl", "is-enabled"] else self.rc
        return subprocess.CompletedProcess(argv, rc, out, "")


class Root:
    def __init__(self, test):
        self.d = pathlib.Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.d)
        for rel in (vs.SYSCTL_CONF, vs.WIFI_CONF):
            p = self.d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(INC / rel, p)
        (self.d / "sys/module/apparmor/parameters").mkdir(parents=True)
        (self.d / vs.APPARMOR_PARAM).write_text("Y\n")

    def __str__(self):
        return str(self.d)


class StatusTests(unittest.TestCase):
    def test_everything_on_by_default(self):
        items = vs.status(str(Root(self)), FakeRunner())
        self.assertEqual([i["id"] for i in items], list(vs.FEATURES))
        on = {i["id"]: i["on"] for i in items}
        self.assertEqual(on, {"kernel": True, "wifi-mac": True, "apparmor": True, "auto-updates": None})
        self.assertTrue(all(i["title"] and i["about"] and i["detail"] for i in items))

    def test_missing_files_and_package_read_as_not_in_build(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        items = {i["id"]: i for i in vs.status(str(d), FakeRunner(unit="not-found"))}
        self.assertIsNone(items["kernel"]["on"])
        self.assertIsNone(items["wifi-mac"]["on"])
        self.assertIsNone(items["apparmor"]["on"])

    def test_apparmor_enabled_but_kernel_off_is_explained(self):
        r = Root(self)
        (r.d / vs.APPARMOR_PARAM).write_text("N\n")
        aa = vs.status(str(r), FakeRunner())[2]
        self.assertTrue(aa["on"])
        self.assertIn("kernel has AppArmor off", aa["detail"])


class SwitchTests(unittest.TestCase):
    def test_kernel_off_then_on_restores_the_shipped_file(self):
        r, run = Root(self), FakeRunner()
        shipped = (r.d / vs.SYSCTL_CONF).read_text()
        msg = vs.set_feature("kernel", False, str(r), run)
        self.assertIn("after the next restart", msg)
        self.assertFalse((r.d / vs.SYSCTL_CONF).exists())
        self.assertEqual((r.d / (vs.SYSCTL_CONF + ".off")).read_text(), shipped)
        self.assertIs(vs.status(str(r), run)[0]["on"], False)
        self.assertIn("already off", vs.set_feature("kernel", False, str(r), run))
        vs.set_feature("kernel", True, str(r), run)
        self.assertEqual((r.d / vs.SYSCTL_CONF).read_text(), shipped)
        self.assertIn(["sysctl", "-q", "-p", str(r.d / vs.SYSCTL_CONF)], run.calls)

    def test_wifi_switch_reloads_networkmanager_config(self):
        r, run = Root(self), FakeRunner()
        vs.set_feature("wifi-mac", False, str(r), run)
        self.assertTrue((r.d / (vs.WIFI_CONF + ".off")).exists())
        self.assertIn(["nmcli", "general", "reload", "conf"], run.calls)
        self.assertIn("next time Wi-Fi connects", vs.set_feature("wifi-mac", True, str(r), run))

    def test_apparmor_off_disables_and_unloads(self):
        r, run = Root(self), FakeRunner()
        vs.set_feature("apparmor", False, str(r), run)
        self.assertIn(["systemctl", "disable", "apparmor.service"], run.calls)
        self.assertIn(["aa-teardown"], run.calls)
        vs.set_feature("apparmor", True, str(r), run)
        self.assertIn(["systemctl", "enable", "--now", "apparmor.service"], run.calls)

    def test_auto_updates_only_on_an_installed_pc(self):
        r = Root(self)
        with self.assertRaises(vs.SecurityError):
            vs.set_feature("auto-updates", True, str(r), FakeRunner())
        self.assertFalse((r.d / vs.AUTO_CONF).exists())
        (r.d / vs.INSTALLED_MARKER).parent.mkdir(parents=True)
        (r.d / vs.INSTALLED_MARKER).write_text("")
        self.assertIs(vs.status(str(r), FakeRunner())[3]["on"], False)   # installed, file not written yet
        vs.set_feature("auto-updates", True, str(r), FakeRunner())
        self.assertIn('APT::Periodic::Unattended-Upgrade "1";', (r.d / vs.AUTO_CONF).read_text())
        self.assertIs(vs.status(str(r), FakeRunner())[3]["on"], True)
        vs.set_feature("auto-updates", False, str(r), FakeRunner())
        text = (r.d / vs.AUTO_CONF).read_text()
        self.assertIn('APT::Periodic::Unattended-Upgrade "0";', text)
        self.assertIn('APT::Periodic::Update-Package-Lists "0";', text)
        self.assertIs(vs.status(str(r), FakeRunner())[3]["on"], False)

    def test_finalize_writes_the_same_on_file_the_switch_writes(self):
        fin = (BASE / "installer-preview/victor-install-finalize").read_text()
        body = re.search(r"cat > /etc/apt/apt\.conf\.d/52victor-auto-upgrades <<'CONF'\n(.*?)CONF\n", fin, re.S).group(1)
        self.assertEqual(body, vs.AUTO_TEXT.format(word="on", n="1"))

    def test_apparmor_failure_is_reported(self):
        with self.assertRaises(vs.SecurityError):
            vs.set_feature("apparmor", True, str(Root(self)), FakeRunner(rc=1))

    def test_unknown_feature_and_symlink_are_refused(self):
        r = Root(self)
        with self.assertRaises(vs.SecurityError):
            vs.set_feature("firewall", False, str(r), FakeRunner())
        target = r.d / "elsewhere"
        target.write_text("x")
        os.symlink(target, r.d / (vs.WIFI_CONF + ".off"))
        with self.assertRaises(vs.SecurityError):
            vs.set_feature("wifi-mac", False, str(r), FakeRunner())
        self.assertTrue((r.d / vs.WIFI_CONF).is_file())


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class PasswordTests(unittest.TestCase):
    def test_password_check(self):
        h = make_hash()
        self.assertTrue(vs.check_password(h, "correct horse"))
        self.assertFalse(vs.check_password(h, "wrong"))
        with self.assertRaises(vs.SecurityError):
            vs.check_password("$1$old$md5", "x")

    def test_locked_owner_needs_no_password(self):
        self.assertFalse(vs.password_needed("!"))
        self.assertFalse(vs.password_needed("*"))
        self.assertFalse(vs.password_needed(""))
        self.assertTrue(vs.password_needed(make_hash()))

    def test_owner_hash_reads_shadow_under_root(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / "etc").mkdir()
        (d / "etc/shadow").write_text("root:*:1::::::\nvictor:$6$s$h:2::::::\n")
        self.assertEqual(vs.owner_hash(str(d)), "$6$s$h")
        self.assertEqual(vs.owner_hash(str(d), "nobody"), "!")


class ShippedFilesTests(unittest.TestCase):
    def test_sysctl_file_keeps_features_working(self):
        conf = (INC / vs.SYSCTL_CONF).read_text()
        keys = dict(re.findall(r"(?m)^([\w.]+) = (\S+)$", conf))
        # loose reverse-path filtering keeps Tailscale routing; forwarding, user namespaces and perf are untouched
        self.assertEqual(keys["net.ipv4.conf.all.rp_filter"], "2")
        for untouched in ("net.ipv4.ip_forward", "kernel.unprivileged_userns_clone", "kernel.perf_event_paranoid",
                          "vm.overcommit_memory", "kernel.core_pattern"):
            self.assertNotIn(untouched, keys)
        self.assertEqual(keys["kernel.yama.ptrace_scope"], "1")
        lines = [l for l in conf.splitlines() if l and not l.startswith("#")]
        self.assertEqual(len(lines), len(keys), "every non-comment line is one key = value")

    def test_wifi_privacy_is_wifi_only(self):
        conf = (INC / vs.WIFI_CONF).read_text()
        self.assertIn("match-device=type:wifi", conf)
        self.assertIn("wifi.cloned-mac-address=stable", conf)
        self.assertNotIn("ethernet.cloned-mac-address", conf)

    @unittest.skipUnless(shutil.which("apt-config"), "apt-config not available")
    def test_unattended_upgrades_are_security_only(self):
        """Debian's default origins plus ours, read by the real apt-config: only Debian-Security is left."""
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        parts = d / "apt.conf.d"
        parts.mkdir()
        shutil.copy(INC / "etc/apt/apt.conf.d/51victor-unattended-upgrades", parts)
        (parts / "50unattended-upgrades").write_text(
            'Unattended-Upgrade::Origins-Pattern {\n "origin=Debian,codename=${distro_codename},label=Debian";\n'
            ' "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";\n};\n')
        (parts / "20auto-upgrades").write_text('APT::Periodic::Unattended-Upgrade "1";\n')
        (parts / "52victor-auto-upgrades").write_text(vs.AUTO_TEXT.format(word="off", n="0"))
        (d / "main.conf").write_text(f'Dir::Etc::Parts "{parts}";\n')
        env = dict(os.environ, APT_CONFIG=str(d / "main.conf"))
        dump = lambda key: subprocess.run(["apt-config", "dump", key], env=env, capture_output=True, text=True).stdout
        origins = dump("Unattended-Upgrade::Origins-Pattern")
        self.assertIn("label=Debian-Security", origins)
        self.assertNotIn('label=Debian";', origins)
        self.assertIn('APT::Periodic::Unattended-Upgrade "0";', dump("APT::Periodic::Unattended-Upgrade"))
        self.assertIn('Unattended-Upgrade::Automatic-Reboot "false";', dump("Unattended-Upgrade::Automatic-Reboot"))

    def test_installed_verify_checks_auto_updates(self):
        v = (BASE / "installer-preview/victor-installed-verify").read_text()
        self.assertIn("auto_security_updates_on", v)
        self.assertIn("auto_updates_security_only", v)

    def test_helper_is_in_sudoers_by_exact_path(self):
        sudoers = (INC / "etc/sudoers.d/victor-priv").read_text()
        self.assertIn("victor ALL=(root) NOPASSWD: /usr/local/lib/victorlinux/victor-security-priv\n", sudoers)

    def test_apparmor_in_base_packages(self):
        lst = (BASE / "config/package-lists/10-base.list.chroot").read_text().split()
        self.assertIn("apparmor", lst)
        self.assertIn("apparmor-utils", lst)
        self.assertNotIn("apparmor-profiles", lst)
        self.assertIn("unattended-upgrades", lst)

    def test_tools_are_executable_and_parse(self):
        for rel in ("usr/local/bin/victor-security", "usr/local/lib/victorlinux/victor-security-priv",
                    "usr/local/lib/victorlinux/victorlib/tk_ext/security.py"):
            p = INC / rel
            ast.parse(p.read_text(), str(p))
        for rel in ("usr/local/bin/victor-security", "usr/local/lib/victorlinux/victor-security-priv"):
            self.assertTrue(os.access(INC / rel, os.X_OK), rel)

    def test_tab_defines_build(self):
        tree = ast.parse((LIB / "victorlib/tk_ext/security.py").read_text())
        self.assertIn("build", [n.name for n in tree.body if isinstance(n, ast.FunctionDef)])


class PrivHelperTests(unittest.TestCase):
    """Run the root helper's argument and password gate against a temporary root (as the test user)."""

    def run_priv(self, args, stdin="", root=None, euid_root=True):
        code = (
            "import os, sys, runpy\n"
            f"sys.path.insert(0, {str(LIB)!r})\n"
            "import victorsecurity as vs\n"
            f"os.geteuid = (lambda: 0) if {euid_root!r} else os.geteuid\n"
            "vs._run = lambda argv: __import__('subprocess').CompletedProcess(argv, 0, 'enabled\\n', '')\n"
            "orig = vs.set_feature\n"
            "vs.set_feature = lambda f, on, root='/', runner=None: orig(f, on, os.environ['T'], vs._run)\n"
            "vs.owner_hash = lambda root='/', owner='victor': open(os.environ['T'] + '/hash').read().strip()\n"
            f"sys.argv = ['victor-security-priv', *{list(args)!r}]\n"
            f"runpy.run_path({str(LIB / 'victor-security-priv')!r}, run_name='__main__')\n"
        )
        env = dict(os.environ, T=str(root))
        return subprocess.run([sys.executable, "-I", "-c", code], input=stdin, capture_output=True, text=True, env=env)

    def setUp(self):
        self.root = Root(self)

    def set_hash(self, h):
        (self.root.d / "hash").write_text(h + "\n")

    def test_bad_arguments_are_refused(self):
        self.set_hash("!")
        for args in ([], ["set", "kernel"], ["set", "firewall", "off"], ["set", "kernel", "maybe"], ["run", "x", "y"]):
            r = self.run_priv(args, root=self.root.d)
            self.assertEqual(r.returncode, 2, (args, r.stderr))

    @unittest.skipUnless(shutil.which("openssl"), "openssl not available")
    def test_off_needs_the_owner_password_when_one_is_set(self):
        self.set_hash(make_hash())
        r = self.run_priv(["set", "kernel", "off"], stdin="wrong\n", root=self.root.d)
        self.assertEqual(r.returncode, 2)
        self.assertIn("password is wrong", r.stderr)
        self.assertTrue((self.root.d / vs.SYSCTL_CONF).exists())
        r = self.run_priv(["set", "kernel", "off"], stdin="correct horse\n", root=self.root.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.root.d / vs.SYSCTL_CONF).exists())
        # turning it back on needs no password
        r = self.run_priv(["set", "kernel", "on"], root=self.root.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.root.d / vs.SYSCTL_CONF).exists())

    def test_owner_without_password_can_turn_off(self):
        self.set_hash("!")
        r = self.run_priv(["set", "wifi-mac", "off"], root=self.root.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.root.d / (vs.WIFI_CONF + ".off")).exists())


if __name__ == "__main__":
    unittest.main()
