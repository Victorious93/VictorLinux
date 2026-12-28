"""Debian edition: optional remote storage (victor-ctl remote, victor-priv remote-mount/umount, Tk tab).

Uses temporary folders only. Nothing is mounted, no network or cloud service is contacted, and no real drive is touched.
The shared logic is victorremote.py from the Arch edition (copied in at build time), so tests load it from airootfs.
"""
import contextlib, importlib.machinery, importlib.util, io, json, os, shutil, stat, sys, tempfile, types, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux")
SHARED = os.path.join(HERE, "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path[:0] = [LIB, SHARED]
import victorremote as vr  # noqa: E402
from victorlib import remotestore, models, llama  # noqa: E402
from victorlib.common import VictorError  # noqa: E402
from victorlib.ctl_ext import remote as cli  # noqa: E402

PW = "Debian-remote-secret-pw-42"


def priv_module():
    loader = importlib.machinery.SourceFileLoader("deb_victor_priv_remote", os.path.join(LIB, "victor-priv"))
    spec = importlib.util.spec_from_loader("deb_victor_priv_remote", loader)
    m = importlib.util.module_from_spec(spec); loader.exec_module(m)
    return m


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vic56-", dir="/tmp")
        self.data = os.path.join(self.tmp, "data"); os.makedirs(self.data)
        self.run = os.path.join(self.tmp, "run"); os.makedirs(self.run)
        self.env = mock.patch.dict(os.environ, {"VICTOR_RUN": self.run})
        self.env.start()
        os.environ.pop("VICTOR_DATA", None)
        os.environ.pop("VICTOR_REMOTE_MOUNT_BASE", None)
        # the Debian data root: /run/victor/root -> data
        os.symlink(self.data, os.path.join(self.run, "root"))
        remotestore.ROOT_LINK = os.path.join(self.run, "root")
        remotestore.module()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args, stdin=None):
        """Run victor-ctl remote ... in-process through argparse-free dispatch: returns (rc, stdout, stderr)."""
        import subprocess
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([LIB, SHARED]))
        code = ("import sys; sys.argv=['victor-ctl']+sys.argv[1:]; sys.path[:0]=[%r, %r]; "
                "import runpy; runpy.run_path(%r, run_name='__main__')") % (LIB, SHARED, os.path.join(LIB, "..", "..", "bin", "victor-ctl"))
        p = subprocess.run([sys.executable, "-c", code, "--json", "remote", *args], input=stdin, capture_output=True, text=True, env=env, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def enable(self):
        rc, out, err = self.cli("enable")
        self.assertEqual(rc, 0, err)

    def add_smb(self, **kw):
        d = {"protocol": "smb", "name": "Home NAS", "host": "nas.local", "share": "docs", "username": "me",
             "password": PW, "confirm_save_credentials": True, "roles": ["documents"]}
        d.update(kw)
        return self.cli("add", "--definition-stdin", stdin=json.dumps(d))


class Defaults(Base):
    def test_off_by_default_and_nothing_written(self):
        rc, out, err = self.cli("status")
        self.assertEqual(rc, 0, err)
        s = json.loads(out)
        self.assertFalse(s["enabled"])
        self.assertEqual(s["remotes"], [])
        self.assertTrue(s["available_state"])
        self.assertFalse(os.path.exists(os.path.join(self.data, "config", "remote-storage")))

    def test_add_refused_while_off(self):
        rc, out, err = self.add_smb()
        self.assertEqual(rc, 2)
        self.assertIn("off", err)
        self.assertNotIn(PW, out + err)
        self.assertFalse(os.path.exists(os.path.join(self.data, "config", "remote-storage")))

    def test_connect_refused_while_off(self):
        rc, out, err = self.cli("connect", "home-nas", "--confirm")
        self.assertEqual(rc, 2)
        self.assertIn("off", err)

    def test_no_data_root_is_graceful(self):
        os.unlink(os.path.join(self.run, "root"))
        rc, out, err = self.cli("status")
        self.assertEqual(rc, 0, err)
        s = json.loads(out)
        self.assertFalse(s["enabled"])
        self.assertFalse(s["available_state"])

    def test_uses_debian_data_root_not_arch_state(self):
        self.assertEqual(remotestore.data_root(), os.path.realpath(self.data))


class Credentials(Base):
    def creds(self):
        return os.path.join(self.data, "config", "remote-storage", "credentials.json")

    def test_credentials_are_owner_only_and_never_printed(self):
        self.enable()
        rc, out, err = self.add_smb()
        self.assertEqual(rc, 0, err)
        self.assertEqual(mode(self.creds()), 0o600)
        self.assertEqual(mode(os.path.dirname(self.creds())), 0o700)
        self.assertIn(PW, open(self.creds()).read())
        for args in (("status",), ("destinations",)):
            rc, o, e = self.cli(*args)
            self.assertEqual(rc, 0, e)
            self.assertNotIn(PW, o + e)
        self.assertNotIn(PW, out + err)
        s = json.loads(self.cli("status")[1])
        self.assertTrue(s["remotes"][0]["has_credentials"])

    def test_saving_credentials_needs_confirmation(self):
        self.enable()
        rc, out, err = self.add_smb(confirm_save_credentials=False)
        self.assertEqual(rc, 2)
        self.assertIn("onfirm", err)
        self.assertNotIn(PW, out + err)
        self.assertFalse(os.path.exists(self.creds()))

    def test_credentials_readable_by_others_are_refused(self):
        self.enable()
        self.assertEqual(self.add_smb()[0], 0)
        os.chmod(self.creds(), 0o644)
        rc, out, err = self.cli("status")
        self.assertNotIn(PW, out + err)
        self.assertIn("readable by other accounts", out + err)

    def test_definition_only_from_stdin(self):
        rc, out, err = self.cli("add")
        self.assertNotEqual(rc, 0)
        rc, out, err = self.cli("add", "--definition-stdin", stdin="not json " + PW)
        self.assertEqual(rc, 2)
        self.assertNotIn(PW, out + err)

    def test_remove_deletes_credentials(self):
        self.enable()
        self.add_smb()
        rid = json.loads(self.cli("status")[1])["remotes"][0]["id"]
        rc, out, err = self.cli("remove", rid)
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(self.creds()))

    def test_smb_mount_command_has_no_secret_and_temp_file_is_removed(self):
        self.enable()
        self.add_smb()
        rid = json.loads(self.cli("status")[1])["remotes"][0]["id"]
        seen = {}
        runtime = os.path.join(self.data, "config", "remote-storage", "runtime")

        def runner(argv, stdin=None, timeout=60):
            seen["argv"] = list(argv)
            cf = os.path.join(runtime, rid + ".cifs")
            seen["cred_mode"] = mode(cf) if os.path.exists(cf) else None
            return types.SimpleNamespace(returncode=32, stdout="", stderr="mount error: host is down " + PW)

        with mock.patch.object(vr, "find_tool", lambda n: "/sbin/" + n):
            rc, out = vr.privileged_mount(rid, runner=runner)
        self.assertNotEqual(rc, 0)
        self.assertFalse(any(PW in a for a in seen["argv"]))
        self.assertEqual(seen["cred_mode"], 0o600)
        self.assertFalse(os.path.exists(os.path.join(runtime, rid + ".cifs")))
        self.assertNotIn(PW, out)

    def test_missing_mount_helper_writes_no_credentials_file(self):
        self.enable()
        self.add_smb()
        rid = json.loads(self.cli("status")[1])["remotes"][0]["id"]
        runtime = os.path.join(self.data, "config", "remote-storage", "runtime")
        with mock.patch.object(vr, "find_tool", lambda n: None):
            rc, out = vr.privileged_mount(rid, runner=lambda *a, **k: self.fail("mount must not run"))
        self.assertNotEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(runtime, rid + ".cifs")))


class PrivilegedHelper(Base):
    def test_verbs_registered(self):
        p = priv_module()
        self.assertEqual(p.VERBS["remote-mount"], (p.cmd_remote_mount, 1))
        self.assertEqual(p.VERBS["remote-umount"], (p.cmd_remote_umount, 1))

    def test_mount_refused_while_off_and_bad_id_refused(self):
        p = priv_module()
        for rid in ("home-nas", "../etc", "A B"):
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    p.cmd_remote_mount(rid)


class NoInference(Base):
    def remote_model(self):
        d = os.path.join(self.data, "remote-mounts", "nas")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "m.gguf")
        open(p, "wb").write(b"GGUF")
        return p

    def test_remote_mount_paths_are_refused(self):
        p = self.remote_model()
        self.assertTrue(remotestore.is_remote_path(p))
        self.assertIn("files only", remotestore.inference_refusal(p))
        self.assertIsNone(remotestore.inference_refusal(os.path.join(self.data, "models", "local.gguf")))

    def test_remote_urls_are_refused(self):
        for u in ("smb://nas/docs/m.gguf", "//nas/docs/m.gguf", "sftp://h/m.gguf"):
            self.assertIsNotNone(remotestore.inference_refusal(u), u)

    def test_model_list_hides_links_into_remote_storage(self):
        mdir = os.path.join(self.data, "models"); os.makedirs(mdir)
        open(os.path.join(mdir, "local.gguf"), "wb").write(b"GGUF")
        os.symlink(self.remote_model(), os.path.join(mdir, "remote.gguf"))
        with mock.patch("victorlib.models.data_path", lambda *a: os.path.join(self.data, *a)):
            names = [m["name"] for m in models.list_models()]
        self.assertEqual(names, ["local.gguf"])

    def test_llama_start_refuses_model_linked_to_remote(self):
        mdir = os.path.join(self.data, "models"); os.makedirs(mdir)
        os.symlink(self.remote_model(), os.path.join(mdir, "remote.gguf"))
        cfg = dict(llama.load_config(), model="remote.gguf")
        with mock.patch.object(llama, "llm_disabled_reason", lambda: None), \
             mock.patch.object(llama, "load_config", lambda: cfg), \
             mock.patch.object(llama, "validate", lambda c: []), \
             mock.patch("victorlib.llama.data_path", lambda *a: os.path.join(self.data, *a)), \
             mock.patch.object(llama, "is_running", lambda: self.fail("must refuse before checking the service")):
            with self.assertRaises(VictorError) as cm:
                llama.start()
        self.assertIn("files only", str(cm.exception))

    def test_image_generation_refuses_remote_model(self):
        from victorlib import imagegen
        from victorlib.ctl_ext import imagegen as ig_cli
        p = self.remote_model()
        c = {"enabled": True, "bin": "/bin/true", "model": p, "threads": 0}
        a = types.SimpleNamespace(cmd="generate", prompt="x", negative="", width=64, height=64, steps=1, cfg=1.0, seed=-1,
                                  sampler=imagegen.SAMPLERS[0])
        with mock.patch.object(ig_cli, "_path", lambda: os.path.join(self.data, "config", "imagegen.json")),              mock.patch.object(ig_cli, "_files", lambda: [p]),              mock.patch.object(imagegen, "load", lambda path: c),              mock.patch.object(ig_cli, "data_path", lambda *a: os.path.join(self.data, *a)),              mock.patch.object(imagegen, "generate", lambda *a, **k: self.fail("must not run")):
            with self.assertRaises(VictorError) as cm:
                ig_cli.handle(a)
        self.assertIn("files only", str(cm.exception))


    def _linked_cfg(self, mod):
        mdir = os.path.join(self.data, "models"); os.makedirs(mdir, exist_ok=True)
        os.symlink(self.remote_model(), os.path.join(mdir, "remote.gguf"))
        return dict(mod.llama.load_config(), model="remote.gguf")

    def test_bench_refuses_model_linked_to_remote(self):
        from victorlib import bench
        cfg = self._linked_cfg(bench)
        with mock.patch.object(bench.llama, "load_config", lambda: cfg), \
             mock.patch.object(bench.llama, "is_running", lambda: False), \
             mock.patch("victorlib.bench.data_path", lambda *a: os.path.join(self.data, *a)), \
             mock.patch.object(bench, "run", lambda *a, **k: self.fail("llama-bench must not run on remote storage")):
            with self.assertRaises(VictorError) as cm:
                bench.run_bench()
        self.assertIn("files only", str(cm.exception))

    def test_tune_refuses_model_linked_to_remote(self):
        from victorlib.ctl_ext import tune
        cfg = self._linked_cfg(tune)
        with mock.patch.object(tune.llama, "load_config", lambda: cfg), \
             mock.patch.object(tune.llama, "is_running", lambda: False), \
             mock.patch.object(tune, "data_path", lambda *a: os.path.join(self.data, *a)), \
             mock.patch.object(tune, "run", lambda *a, **k: self.fail("llama-bench must not run on remote storage")):
            with self.assertRaises(VictorError) as cm:
                tune.handle(types.SimpleNamespace(cmd="run"))
        self.assertIn("files only", str(cm.exception))

class Wiring(unittest.TestCase):
    def test_shared_module_installed_by_build(self):
        s = open(os.path.join(HERE, "..", "build.sh")).read()
        self.assertIn("victorremote.py", s)

    def test_tools_packaged(self):
        s = open(os.path.join(HERE, "..", "config", "package-lists", "10-base.list.chroot")).read().split()
        for pkg in ("cifs-utils", "nfs-common", "sshfs", "rclone", "fuse3"):
            self.assertIn(pkg, s)

    def test_tk_tab_is_english_and_sends_secrets_on_stdin(self):
        s = open(os.path.join(LIB, "victorlib", "tk_ext", "remote.py"), encoding="utf-8").read()
        self.assertIn('"--definition-stdin"', s)
        self.assertIn('show="*"', s)
        self.assertIn("never used for AI", s)
        self.assertTrue(all(ord(ch) < 0x250 or ch in "…" for ch in s))


if __name__ == "__main__":
    unittest.main()
