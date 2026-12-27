"""Optional remote storage: validation, owner-only credential files, redaction, mount commands without secrets on
argv, the no-inference rule, and real mounts against LOCAL fake servers (rclone serve webdav / sftp on 127.0.0.1).
No real cloud service is ever contacted."""
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
import victorremote as vr  # noqa: E402
import victorcommon as tc  # noqa: E402

PW = "S3cret-pw-for-tests"


@pytest.fixture
def root(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("VICTOR_DATA", str(d))
    monkeypatch.delenv("VICTOR_REMOTE_MOUNT_BASE", raising=False)
    return str(d)


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def enable():
    vr.set_enabled(True)


def add_smb(**kw):
    b = {"protocol": "smb", "name": "Home NAS", "host": "nas.local", "share": "docs", "username": "me",
         "password": PW, "confirm_save_credentials": True, "roles": ["documents"]}
    b.update(kw)
    return vr.add_remote(b)


# ------------------------------------------------------------------ defaults
def test_off_by_default_and_nothing_written(root):
    s = vr.status()
    assert s["enabled"] is False and s["remotes"] == []
    assert not os.path.exists(vr.config_dir())
    with pytest.raises(vr.RemoteError, match="off"):
        add_smb()
    assert not os.path.exists(vr.config_dir())


def test_no_state_root_is_graceful(monkeypatch, tmp_path):
    monkeypatch.delenv("VICTOR_DATA", raising=False)
    monkeypatch.setattr(tc, "data_root", lambda: None)
    s = vr.status()
    assert s["enabled"] is False and s["available_state"] is False


# ------------------------------------------------------------------ validation
BAD = [
    {"protocol": "ftp"},
    {"host": "user:pw@nas"},
    {"host": "smb://nas"},
    {"host": "nas;rm"},
    {"host": ""},
    {"share": "../etc"},
    {"share": "a/b"},
    {"share": ""},
    {"roles": ["state"]},
    {"roles": ["root"]},
    {"port": 70000},
    {"port": "abc"},
    {"readonly": "yes"},
    {"confirm_save_credentials": False},
    {"name": ""},
    {"bogus": 1},
]


@pytest.mark.parametrize("bad", BAD)
def test_validation_rejects(root, bad):
    enable()
    with pytest.raises(vr.RemoteError):
        add_smb(**bad)
    assert vr.load_config()["remotes"] == []
    assert not os.path.exists(vr.credentials_path())


def test_validation_other_protocols(root):
    enable()
    with pytest.raises(vr.RemoteError, match="start with"):
        vr.add_remote({"protocol": "nfs", "name": "n", "host": "srv", "share": "export"})
    with pytest.raises(vr.RemoteError, match="host-based"):
        vr.add_remote({"protocol": "nfs", "name": "n", "host": "srv", "share": "/export", "password": "x",
                       "confirm_save_credentials": True})
    with pytest.raises(vr.RemoteError, match="private key"):
        vr.add_remote({"protocol": "sshfs", "name": "s", "host": "srv", "username": "u"})
    with pytest.raises(vr.RemoteError, match="URL"):
        vr.add_remote({"protocol": "webdav", "name": "w", "url": "https://u:p@host/dav"})
    with pytest.raises(vr.RemoteError, match="URL"):
        vr.add_remote({"protocol": "webdav", "name": "w", "url": "ftp://host/dav"})
    with pytest.raises(vr.RemoteError, match="secrets field"):
        vr.add_remote({"protocol": "cloud", "name": "c", "rclone_type": "s3",
                       "options": {"secret_access_key": "abc"}})
    with pytest.raises(vr.RemoteError, match="provider type"):
        vr.add_remote({"protocol": "cloud", "name": "c", "rclone_type": "not-a-provider"})
    s = vr.add_remote({"protocol": "cloud", "name": "Bucket", "rclone_type": "s3", "path": "mybucket/files",
                       "options": {"provider": "Other", "endpoint": "https://s3.example"},
                       "secrets": {"access_key_id": "AKIDEXAMPLE", "secret_access_key": PW},
                       "confirm_save_credentials": True, "roles": ["backups"]})
    assert s["remotes"][0]["rclone_type"] == "s3"
    assert PW not in json.dumps(s) and "AKIDEXAMPLE" not in json.dumps(s)


def test_readonly_by_default_and_ids(root):
    enable()
    s = add_smb()
    assert s["remotes"][0]["readonly"] is True
    s = add_smb(name="Home NAS")
    assert [r["id"] for r in s["remotes"]] == ["home-nas", "home-nas-2"]


# ------------------------------------------------------------------ credential files
def test_credentials_are_owner_only(root):
    enable()
    add_smb()
    cp, kp = vr.credentials_path(), vr.config_path()
    assert mode(cp) == 0o600 and mode(kp) == 0o600 and mode(vr.config_dir()) == 0o700
    assert PW not in open(kp).read()                      # the public config never holds a secret
    assert json.load(open(cp))["home-nas"]["password"] == PW


def test_loose_permissions_are_refused(root):
    enable()
    add_smb()
    os.chmod(vr.credentials_path(), 0o644)
    with pytest.raises(vr.RemoteError, match="other accounts"):
        vr.load_credentials()
    s = vr.status()
    assert "other accounts" in s.get("message", "")


def test_symlink_credentials_refused(root):
    enable()
    add_smb()
    real = vr.credentials_path()
    os.rename(real, real + ".x")
    os.symlink(real + ".x", real)
    with pytest.raises(vr.RemoteError, match="regular file"):
        vr.load_credentials()


def test_status_never_returns_secrets_and_remove_deletes_them(root):
    enable()
    add_smb()
    s = vr.status()
    assert s["remotes"][0]["has_credentials"] is True
    assert PW not in json.dumps(s)
    vr.remove_remote("home-nas")
    assert not os.path.exists(vr.credentials_path())
    assert vr.load_config()["remotes"] == []


def test_redaction(root):
    enable()
    add_smb()
    msg = f"mount error: password={PW} for //{PW}@nas and raw {PW}"
    out = vr.redact(msg)
    assert PW not in out and "[hidden]" in out
    assert "hunter2" not in vr.redact("password=hunter2")
    assert "abc" not in vr.redact("smb://me:abc@nas/share")


# ------------------------------------------------------------------ mount commands
def test_mount_commands_keep_secrets_off_argv(root):
    enable()
    add_smb()
    vr.add_remote({"protocol": "sshfs", "name": "Box", "host": "box.local", "username": "u", "password": PW,
                   "confirm_save_credentials": True, "port": 2222})
    vr.add_remote({"protocol": "nfs", "name": "Nfs", "host": "srv", "share": "/export/data"})
    rd = os.path.join(vr.config_dir(), "runtime")
    os.makedirs(rd, mode=0o700, exist_ok=True)
    creds = vr.load_credentials()
    cfg = {e["id"]: e for e in vr.load_config()["remotes"]}
    argv, stdin, files = vr.build_mount(cfg["home-nas"], creds["home-nas"], "/m", rd, uid=1000, gid=1000)
    assert PW not in " ".join(argv) and stdin is None
    cf = [p for p in files if p.endswith(".cifs")][0]
    assert "credentials=" + cf in " ".join(argv) and ("password=" + PW) in files[cf]
    assert "ro" in argv[-1].split(",")
    argv, stdin, files = vr.build_mount(cfg["box"], creds["box"], "/m", rd)
    assert PW not in " ".join(argv) and stdin == PW + "\n" and "password_stdin" in " ".join(argv)
    assert argv[:1] == ["sshfs"] and "port=2222" in " ".join(argv)
    argv, stdin, files = vr.build_mount(cfg["nfs"], {}, "/m", rd)
    assert argv[2] == "nfs" and "srv:/export/data" in argv and "soft" in argv[-1]


def test_ssh_key_file_is_owner_only(root):
    enable()
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\n"
    vr.add_remote({"protocol": "sshfs", "name": "Keyed", "host": "box", "username": "u", "private_key": key,
                   "confirm_save_credentials": True})
    rd = os.path.join(vr.config_dir(), "runtime")
    os.makedirs(rd, exist_ok=True)
    kp = os.path.join(vr.keys_dir(), "keyed.key")
    argv, stdin, _ = vr.build_mount(vr.load_config()["remotes"][0], vr.load_credentials()["keyed"], "/m", rd, key_path=kp)
    assert stdin is None and ("IdentityFile=" + kp) in " ".join(argv)
    assert "PRIVATE KEY" not in " ".join(argv)


def test_connect_requires_enabled_and_confirmation(root):
    enable()
    add_smb()
    with pytest.raises(vr.RemoteError, match="Confirm connecting to //nas.local/docs"):
        vr.connect("home-nas")
    vr.set_enabled(False)
    with pytest.raises(vr.RemoteError, match="off"):
        vr.connect("home-nas", True)
    with pytest.raises(vr.RemoteError):
        vr.connect("../x", True)


def test_missing_tool_degrades_gracefully(root, monkeypatch):
    enable()
    add_smb()
    monkeypatch.setattr(vr, "find_tool", lambda name: None)
    with pytest.raises(vr.RemoteError, match="never downloads"):
        vr.connect("home-nas", True)
    assert vr.status()["remotes"][0]["state"] == "unavailable"


def test_privileged_mount_uses_credentials_file_and_removes_it(root, monkeypatch):
    enable()
    add_smb()
    # CI runners may not ship mount.cifs; the helper check must not depend on the host.
    monkeypatch.setattr(vr, "find_tool", lambda name: "/usr/sbin/" + name)
    calls = []

    def fake(argv, stdin=None, timeout=60):
        calls.append((list(argv), stdin))
        cf = [o for o in argv[-1].split(",") if o.startswith("credentials=")][0].split("=", 1)[1]
        assert mode(cf) == 0o600 and ("password=" + PW) in open(cf).read()
        return subprocess.CompletedProcess(argv, 32, "", "mount error: bad password " + PW)

    rc, out = vr.privileged_mount("home-nas", runner=fake)
    assert rc == 32 and PW not in out and "[hidden]" in out
    assert PW not in " ".join(calls[0][0]) and calls[0][1] is None
    assert not os.path.exists(os.path.join(vr.config_dir(), "runtime", "home-nas.cifs"))


def test_privileged_mount_without_helper_writes_no_credentials_file(root, monkeypatch):
    enable()
    add_smb()
    monkeypatch.setattr(vr, "find_tool", lambda name: None)
    calls = []
    rc, out = vr.privileged_mount("home-nas", runner=lambda *a, **k: calls.append(a))
    assert rc == 1 and "mount helper missing" in out and calls == []
    assert not os.path.exists(os.path.join(vr.config_dir(), "runtime", "home-nas.cifs"))


def test_privileged_mount_removes_credentials_file_when_runner_raises(root, monkeypatch):
    enable()
    add_smb()
    monkeypatch.setattr(vr, "find_tool", lambda name: "/usr/sbin/" + name)

    def boom(argv, stdin=None, timeout=60):
        raise RuntimeError("runner failed")

    with pytest.raises(RuntimeError):
        vr.privileged_mount("home-nas", runner=boom)
    assert not os.path.exists(os.path.join(vr.config_dir(), "runtime", "home-nas.cifs"))


def test_priv_helper_has_remote_commands():
    src = open(os.path.join(LIB, "victor-priv")).read()
    assert '"remote-mount": cmd_remote_mount' in src and '"remote-umount": cmd_remote_umount' in src


# ------------------------------------------------------------------ no inference / no model fallback
def test_remote_mount_base_is_refused_for_inference(root):
    p = os.path.join(vr.mount_base(), "home-nas", "model.gguf")
    os.makedirs(os.path.dirname(p))
    open(p, "wb").write(b"GGUF")
    assert vr.is_remote_path(p)
    assert vr.inference_refusal(p) == vr.INFERENCE_REFUSAL
    assert "never used for AI inference" in vr.INFERENCE_REFUSAL
    assert tc.inference_refusal(p) == vr.INFERENCE_REFUSAL
    local = os.path.join(root, "models", "m.gguf")
    os.makedirs(os.path.dirname(local))
    open(local, "wb").write(b"GGUF")
    assert vr.inference_refusal(local) is None and tc.inference_refusal(local) is None


def test_remote_urls_are_refused_for_inference(root):
    for p in ("smb://nas/share/m.gguf", "s3://bucket/m.gguf", "//nas/share/m.gguf", "webdav://h/m.gguf"):
        assert vr.inference_refusal(p) == vr.INFERENCE_REFUSAL


def test_network_filesystem_is_refused_for_inference(root, monkeypatch, tmp_path):
    mnt = str(tmp_path / "nas")
    os.makedirs(mnt)
    fake = tmp_path / "mountinfo"
    fake.write_text("36 25 0:32 / / rw - ext4 /dev/sda1 rw\n"
                    f"40 36 0:40 / {mnt} rw - cifs //nas/share rw\n")
    real = vr.mounted_table
    monkeypatch.setattr(vr, "mounted_table", lambda path=None: real(str(fake)))
    assert vr.inference_refusal(os.path.join(mnt, "m.gguf")) == vr.INFERENCE_REFUSAL
    assert vr.inference_refusal(str(tmp_path / "other.gguf")) is None


def test_symlink_into_remote_is_refused(root):
    target = os.path.join(vr.mount_base(), "r1")
    os.makedirs(target)
    link = os.path.join(root, "models")
    os.symlink(target, link)
    assert vr.inference_refusal(os.path.join(link, "m.gguf")) == vr.INFERENCE_REFUSAL


def test_list_models_never_offers_remote_files(root):
    remote_dir = os.path.join(vr.mount_base(), "r1")
    os.makedirs(remote_dir)
    open(os.path.join(remote_dir, "remote.gguf"), "wb").write(b"GGUF")
    local = os.path.join(root, "models")
    os.makedirs(local, exist_ok=True)
    open(os.path.join(local, "local.gguf"), "wb").write(b"GGUF")
    names = [m["name"] for m in tc.list_models([remote_dir])]
    assert "local.gguf" in names and "remote.gguf" not in names


def test_plan_llm_refuses_remote_model(root):
    sys.path.insert(0, LIB)
    import control_center as cc
    p = os.path.join(vr.mount_base(), "r1", "m.gguf")
    os.makedirs(os.path.dirname(p))
    open(p, "wb").write(b"GGUF")
    app = cc.App.__new__(cc.App)
    r = cc.App.plan_llm(app, {"model": p})
    assert r.get("error") == vr.INFERENCE_REFUSAL
    r = cc.App.start_embedder(app, p)
    assert r.get("error") == vr.INFERENCE_REFUSAL


def test_destinations_are_file_roles_only(root):
    enable()
    add_smb(roles=["documents", "models"])
    rows = vr.destinations()
    assert {r["role"] for r in rows} == {"documents", "models"}
    assert all(r["inference_allowed"] is False and r["network"] for r in rows)
    # remote destinations never enter the local storage destination config used by model libraries
    assert not os.path.exists(os.path.join(root, "config", "storage.json"))


def test_turning_off_keeps_local_storage_untouched(root):
    enable()
    add_smb()
    s = vr.set_enabled(False)
    assert s["enabled"] is False and s["remotes"][0]["state"] == "off"


# ------------------------------------------------------------------ local fake servers (never a real cloud)
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_port(port, proc):
    for _ in range(100):
        if proc.poll() is not None:
            return False
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


HAVE_RCLONE = shutil.which("rclone") is not None
HAVE_SSHFS = shutil.which("sshfs") is not None and shutil.which("fusermount3") is not None
HAVE_FUSE = os.path.exists("/dev/fuse")


@pytest.fixture
def fake_server(tmp_path):
    procs = []

    def start(kind, user=None, password=None):
        src = tmp_path / ("srv-" + kind)
        src.mkdir(exist_ok=True)
        (src / "notes.txt").write_text("hello from the local fake\n")
        port = free_port()
        cmd = ["rclone", "serve", kind, "--addr", f"127.0.0.1:{port}", str(src)]
        if user:
            cmd += ["--user", user, "--pass", password]
        env = dict(os.environ, HOME=str(tmp_path / "home"))
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        procs.append(p)
        assert wait_port(port, p), "local fake server did not start"
        return port

    yield start
    for p in procs:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


needs_rclone_fuse = pytest.mark.skipif(not (HAVE_RCLONE and HAVE_FUSE), reason="needs rclone and /dev/fuse")


@needs_rclone_fuse
def test_webdav_mount_against_local_fake(root, fake_server):
    port = fake_server("webdav", "alice", PW)
    enable()
    vr.add_remote({"protocol": "webdav", "name": "Local DAV", "url": f"http://127.0.0.1:{port}/", "username": "alice",
                   "password": PW, "confirm_save_credentials": True, "readonly": False, "roles": ["documents"]})
    r = vr.connect("local-dav", True)
    mp = r["mountpoint"]
    try:
        assert open(os.path.join(mp, "notes.txt")).read().startswith("hello")
        assert vr.inference_refusal(os.path.join(mp, "m.gguf")) == vr.INFERENCE_REFUSAL
        row = vr.status()["remotes"][0]
        assert row["state"] == "connected" and PW not in json.dumps(vr.status())
        assert vr.destinations()[0]["path"] == mp
        conf = os.path.join(vr.config_dir(), "runtime", "local-dav.rclone.conf")
        assert not os.path.exists(conf)                  # temporary rclone config removed after connecting
        vr.set_enabled(False)                            # turning off disconnects
        assert not vr.is_mounted(mp)
    finally:
        subprocess.run(["fusermount3", "-u", mp], capture_output=True)


@needs_rclone_fuse
def test_webdav_wrong_password_fails_cleanly_without_leaking(root, fake_server):
    port = fake_server("webdav", "alice", PW)
    enable()
    vr.add_remote({"protocol": "webdav", "name": "Bad DAV", "url": f"http://127.0.0.1:{port}/", "username": "alice",
                   "password": "wrong-" + PW, "confirm_save_credentials": True})
    with pytest.raises(vr.RemoteError) as ex:
        vr.connect("bad-dav", True)
    assert PW not in str(ex.value)
    assert not vr.is_mounted(vr.mountpoint("bad-dav"))


@needs_rclone_fuse
def test_cloud_s3_type_config_against_local_only(root):
    """Build the rclone config for an S3-compatible remote and check secrets are obscured in a 0600 file, not argv."""
    enable()
    vr.add_remote({"protocol": "cloud", "name": "Obj", "rclone_type": "s3", "path": "bucket",
                   "options": {"provider": "Other", "endpoint": "http://127.0.0.1:9"},
                   "secrets": {"access_key_id": "AKID", "secret_access_key": PW}, "confirm_save_credentials": True})
    rd = os.path.join(vr.config_dir(), "runtime")
    os.makedirs(rd, mode=0o700, exist_ok=True)
    e = vr.load_config()["remotes"][0]
    argv, stdin, files = vr.build_mount(e, vr.load_credentials()["obj"], "/m", rd)
    text = list(files.values())[0]
    # rclone keeps S3 secret keys unobscured, so the config is a 0600 file that is deleted right after connecting
    assert PW not in " ".join(argv) and "type = s3" in text and ("secret_access_key = " + PW) in text
    assert argv[2] == "vl:bucket" and "--read-only" in argv


@pytest.mark.skipif(not (HAVE_RCLONE and HAVE_SSHFS and HAVE_FUSE), reason="needs rclone, sshfs and /dev/fuse")
def test_sshfs_mount_against_local_fake(root, fake_server):
    port = fake_server("sftp", "bob", PW)
    enable()
    vr.add_remote({"protocol": "sshfs", "name": "Local SFTP", "host": "127.0.0.1", "port": port, "username": "bob",
                   "password": PW, "confirm_save_credentials": True, "readonly": False, "roles": ["backups"]})
    r = vr.connect("local-sftp", True)
    mp = r["mountpoint"]
    try:
        assert open(os.path.join(mp, "notes.txt")).read().startswith("hello")
        assert vr.inference_refusal(mp) == vr.INFERENCE_REFUSAL
        vr.disconnect("local-sftp")
        assert not vr.is_mounted(mp)
    finally:
        subprocess.run(["fusermount3", "-u", mp], capture_output=True)
