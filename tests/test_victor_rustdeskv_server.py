"""The private RustDeskV server: private networks only, off until turned on, key kept, never a public address."""
import base64
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

import pytest

from test_victor_rustdeskv import ARCH, DEB, read

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ARCH, "usr", "local", "lib", "victorlinux"))
import victorrdserver as rs  # noqa: E402
import victorrustdeskv as rv  # noqa: E402

LAN = {"scope": "lan", "iface": "eth0", "addr": "192.168.1.8", "subnet": "192.168.1.0/24"}
MESH = {"scope": "mesh", "iface": "tailscale0", "addr": "100.64.0.10", "subnet": "100.64.0.0/10"}
PUB = base64.b64encode(b"p" * 32).decode()
SEC = base64.b64encode(b"s" * 32 + b"p" * 32).decode()


@pytest.mark.parametrize("cfg", [LAN, MESH])
def test_private_scopes_accepted(cfg):
    assert rs.validate_scope(cfg) == cfg


@pytest.mark.parametrize("change", [
    {"addr": "8.8.8.8", "subnet": "8.8.8.0/24"},              # public
    {"addr": "100.70.0.2", "subnet": "100.64.0.0/10"},        # carrier NAT is not a home network
    {"subnet": "0.0.0.0/0"},
    {"subnet": "192.168.2.0/24"},                             # address outside the saved network
    {"iface": "lo"}, {"iface": "tailscale0"}, {"iface": 'eth0" . 0.0.0.0/0'}, {"scope": "any"},
])
def test_anything_else_refused(change):
    with pytest.raises(rs.ServerError):
        rs.validate_scope({**LAN, **change})


def test_mesh_scope_only_on_the_mesh_interface():
    with pytest.raises(rs.ServerError):
        rs.validate_scope({**MESH, "iface": "eth0"})
    with pytest.raises(rs.ServerError):
        rs.validate_scope({**MESH, "subnet": "0.0.0.0/0"})


def test_key_pair_is_checked():
    assert rs.valid_pair(SEC, PUB)
    assert not rs.valid_pair(SEC, base64.b64encode(b"q" * 32).decode())
    assert rs.parse_keypair(f"Public Key:  {PUB}\nSecret Key:  {SEC}\n") == (SEC, PUB)
    with pytest.raises(rs.ServerError):
        rs.parse_keypair("nonsense")


class Host:
    """A fake PC: `ip`, `nft`, `systemctl` and the key tool."""
    def __init__(self):
        self.calls, self.active, self.fail = [], set(), False
        self.mesh, self.lan = "100.64.0.10", ("192.168.1.8", 24)
        self.routed, self.extra = True, {}

    def __call__(self, cmd, timeout=30):
        self.calls.append(cmd)
        out = ""
        if cmd[0] == "ip" and "route" in cmd:
            out = json.dumps([{"dev": "eth0"}] if self.lan and self.routed else [])
        elif cmd[0] == "ip" and "dev" not in cmd:
            out = json.dumps([{"ifname": n} for n in ("lo", "tailscale0", "docker0", "eth0", *self.extra)])
        elif cmd[0] == "ip":
            addr = {"tailscale0": (self.mesh, 32) if self.mesh else None, "eth0": self.lan,
                    "lo": ("127.0.0.1", 8), "docker0": ("172.17.0.1", 16), **self.extra}[cmd[-1]]
            out = json.dumps([{"addr_info": [{"family": "inet", "local": addr[0], "prefixlen": addr[1]}]}] if addr else [])
        elif cmd[:2] == ["systemctl", "start"] and not self.fail:
            self.active.update(cmd[2:])
        elif cmd[:2] == ["systemctl", "stop"]:
            self.active.difference_update(cmd[2:])
        elif cmd[:2] == ["systemctl", "is-active"]:
            out = "active\n" if cmd[2] in self.active else "inactive\n"
        elif cmd[0].endswith("rustdesk-utils"):
            out = f"Public Key:  {PUB}\nSecret Key:  {SEC}\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")


@pytest.fixture
def host(tmp_path, monkeypatch):
    h = Host()
    monkeypatch.setattr(rv, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(rv, "RELAY_CONF", str(tmp_path / "relay.conf"))
    (tmp_path / "relay.conf").write_text("# shipped, empty\nkey =\n")
    monkeypatch.setattr(rs, "run", h)
    monkeypatch.setattr(rs, "installed", lambda: True)
    monkeypatch.setattr(rs.time, "sleep", lambda s: None)
    real = rs.safefs.write_file
    monkeypatch.setattr(rs.safefs, "write_file", lambda d, n, data, uid=None, gid=None, mode=0o600: real(d, n, data, mode=mode))
    return h


def persistent(tmp_path):
    (tmp_path / "persist").mkdir(exist_ok=True)
    return os.open(tmp_path / "persist", os.O_RDONLY | os.O_DIRECTORY)


def test_default_is_mesh_and_lan_must_be_asked_for(host):
    host.mesh = None
    with pytest.raises(rs.ServerError, match="server on lan"):
        rs.turn_on("mesh", None)
    assert not os.path.exists(rs.marker())


def test_home_network_without_an_internet_router(host):
    host.routed = False
    assert rs.detect("lan") == LAN                             # the only private network (docker0 is not one)
    host.extra = {"wlan0": ("10.42.0.1", 24)}
    with pytest.raises(rs.ServerError, match="more than one private network"):
        rs.detect("lan")


def test_lan_address_must_be_private(host):
    host.lan = ("203.0.113.5", 24)
    with pytest.raises(rs.ServerError):
        rs.turn_on("lan", None)


def test_turn_on_off_keeps_the_key_and_restores_relay_conf(host, tmp_path):
    before = read(rv.RELAY_CONF)
    fd = persistent(tmp_path)
    rs.turn_on("lan", fd)
    assert os.path.exists(rs.marker()) and host.active == {rs.HBBS_UNIT, rs.HBBR_UNIT}
    assert rs.saved_config() == LAN
    cfg = rv.require_private_relay(rv.load_relay())           # this PC's own host accepts its own server
    assert cfg["rendezvous_server"] == "192.168.1.8:21116" and cfg["key"] == PUB
    assert os.stat(os.path.join(rs.data_dir(), "id_ed25519")).st_mode & 0o777 == 0o600
    info = rs.info(True)
    assert info["on"] and info["key"] == PUB and SEC not in json.dumps(info)
    rs.turn_off(fd)
    assert not os.path.exists(rs.marker()) and host.active == set() and read(rv.RELAY_CONF) == before
    assert rs.public_key() == PUB and rs.saved_config() is None
    assert (tmp_path / "persist" / "server-id_ed25519").exists()
    rs.turn_off(fd, forget_identity=True)
    assert rs.public_key() == "" and not (tmp_path / "persist" / "server-id_ed25519").exists()
    os.close(fd)


def test_a_data_drive_keeps_the_key_but_cannot_turn_the_server_on(host, tmp_path):
    fd = persistent(tmp_path)
    rs.turn_on("lan", fd)
    assert sorted(os.listdir(tmp_path / "persist")) == ["server-id_ed25519", "server-id_ed25519.pub"]
    import shutil
    shutil.rmtree(rv.STATE_DIR)                                # reboot of a live system: RAM is gone, VICTORDATA stays
    assert not os.path.exists(rs.marker()) and rs.saved_config() is None
    host.calls.clear()
    rs.turn_on("lan", fd)                                      # the owner turns it on again: same key, none generated
    assert rs.public_key() == PUB and not any(c[0].endswith("rustdesk-utils") for c in host.calls)
    os.close(fd)


def test_failed_start_leaves_nothing_on(host):
    host.fail = True
    with pytest.raises(rs.ServerError, match="did not start"):
        rs.turn_on("lan", None)
    assert not os.path.exists(rs.marker()) and rs.saved_config() is None


def test_owner_configured_server_is_not_overwritten(host):
    mine = "rendezvous_server = 100.64.0.99:21116\nrelay_server = 100.64.0.99:21117\nkey = " + PUB + "\n"
    with open(rv.RELAY_CONF, "w") as f:
        f.write(mine)
    rs.turn_on("lan", None)
    assert read(rv.RELAY_CONF) == mine
    rs.turn_off(None)
    assert read(rv.RELAY_CONF) == mine


def test_firewall_opens_one_interface_and_network(host):
    rs.fw_open(LAN)
    assert host.calls[-2] == ["nft", "flush", "set", "inet", "victor", "rdsrv_src"]
    assert host.calls[-1][-1] == '{ "eth0" . 192.168.1.0/24 }'


def test_phone_code_matches_the_client_format():
    code = rs.client_config("192.168.1.8", PUB)
    assert code.startswith("config=")
    body = json.loads(base64.urlsafe_b64decode(code[7:][::-1]))
    assert body == {"host": "192.168.1.8:21116", "relay": "192.168.1.8:21117", "api": "", "key": PUB}


@pytest.mark.parametrize("unit", ["hbbs", "hbbr"])
def test_units_are_private_gated_and_key_enforcing(unit):
    for base in (ARCH, DEB):
        text = read(os.path.join(base, f"etc/systemd/system/victor-rustdeskv-{unit}.service"))
        assert "IPAddressDeny=any\n" in text and "DynamicUser=yes" in text
        allow = next(x for x in text.splitlines() if x.startswith("IPAddressAllow="))
        assert not {"any", "0.0.0.0/0", "::/0"} & set(allow.split("=", 1)[1].split())
        assert f"rustdesk-server/{unit} -k _\n" in text
        assert "ConditionPathExists=/var/lib/victorlinux/rustdeskv/server-on" in text


def test_firewall_is_closed_by_default():
    for base in (ARCH, DEB):
        conf = read(os.path.join(base, "etc/nftables.conf"))
        assert "set rdsrv_src { type ifname . ipv4_addr; flags interval; }" in conf
        assert "elements" not in conf.split("set rdsrv_src")[1].split("}")[0]


def test_both_editions_pin_the_same_server():
    ini = read(os.path.join(ROOT, ".ci", "options.ini"))
    env = read(os.path.join(ROOT, "debian-edition", "versions.env"))
    sha = next(x.split("=")[1] for x in env.splitlines() if x.startswith("RUSTDESKV_SERVER_SHA256="))
    ver = next(x.split("=")[1] for x in env.splitlines() if x.startswith("RUSTDESKV_SERVER_VERSION="))
    assert len(sha) == 64 and f"rustdeskv_server = {sha}" in ini and f"server_version = {ver}" in ini
    hook = read(os.path.join(ROOT, "debian-edition", "config", "hooks", "live", "0270-rustdeskv.hook.chroot"))
    prep = read(os.path.join(ROOT, "scripts", "prepare-sources.sh"))
    assert "server checksum mismatch" in hook and "opt checksums rustdeskv_server" in prep


def test_server_key_folder_is_outside_the_secrets_tree_the_boot_mount_reowns(monkeypatch):
    """Booting a persistent drive chowns secrets/ to the desktop user, so a root-only folder in there is refused."""
    path = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux", "victor-rustdeskv-priv")
    loader = importlib.machinery.SourceFileLoader("victor_rustdeskv_priv_srv", path)
    priv = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(priv)
    data = os.path.join(priv.rv.RUN, "data")
    monkeypatch.setattr(priv, "persist_base", lambda: os.path.join(data, "secrets", "rustdeskv"))
    assert priv.server_base() == os.path.join(data, "rustdeskv-server")
    monkeypatch.setattr(priv, "persist_base", lambda: "/mnt/x/security/rustdeskv")   # Arch layout: unchanged
    assert priv.server_base() == "/mnt/x/security/rustdeskv"
    monkeypatch.setattr(priv, "persist_base", lambda: None)                          # temporary session
    assert priv.server_base() is None
