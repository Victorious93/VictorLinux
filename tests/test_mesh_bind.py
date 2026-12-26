"""Mesh-only bind helper: bind the gateway to 100.64.0.0/10 and turn on HTTPS without leaving half-applied settings."""
import json
import subprocess

import pytest

import control_center as cc
import victorcommon as tc
from test_control_api import control, request  # noqa: F401
from test_gateway_keys import _cert


MESH_IP = "100.64.12.34"


def _remote():
    return dict(tc.load_settings()["remote"])


def _write_key():
    cc.APP.new_api_key()


def test_lookup_mesh_ipv4_accepts_cgnat_and_rejects_other_ranges(monkeypatch):
    monkeypatch.setattr(cc.shutil, "which", lambda name: "/usr/bin/tailscale" if name == "tailscale" else None)

    def fake_run(cmd, timeout=30, **kw):
        assert cmd == ["tailscale", "ip", "-4"]
        assert timeout == cc.MESH_BIND_IP_TIMEOUT
        return subprocess.CompletedProcess(cmd, 0, MESH_IP + "\n", "")

    monkeypatch.setattr(cc.victormesh, "run", fake_run)
    ip, err = cc.App().lookup_mesh_bind_ipv4()
    assert ip == MESH_IP and err is None

    monkeypatch.setattr(cc.victormesh, "run", lambda cmd, timeout=30, **kw: subprocess.CompletedProcess(cmd, 0, "192.168.1.9\n", ""))
    ip, err = cc.App().lookup_mesh_bind_ipv4()
    assert ip is None and "100.64.0.0/10" in err


def test_lookup_mesh_not_installed_not_running_timeout_and_empty(monkeypatch):
    app = cc.App()
    monkeypatch.setattr(cc.shutil, "which", lambda name: None)
    ip, err = app.lookup_mesh_bind_ipv4()
    assert ip is None and "not installed" in err

    monkeypatch.setattr(cc.shutil, "which", lambda name: "/usr/bin/tailscale")
    monkeypatch.setattr(cc.victormesh, "run", lambda cmd, timeout=30, **kw: subprocess.CompletedProcess(cmd, 1, "", "failed to connect"))
    ip, err = app.lookup_mesh_bind_ipv4()
    assert ip is None and "not running" in err

    monkeypatch.setattr(cc.victormesh, "run", lambda cmd, timeout=30, **kw: subprocess.CompletedProcess(cmd, 124, "", "timed out"))
    ip, err = app.lookup_mesh_bind_ipv4()
    assert ip is None and "did not answer in time" in err

    monkeypatch.setattr(cc.victormesh, "run", lambda cmd, timeout=30, **kw: subprocess.CompletedProcess(cmd, 0, "\n", ""))
    ip, err = app.lookup_mesh_bind_ipv4()
    assert ip is None and "no 100.64.0.0/10" in err


def test_mesh_bind_happy_path_updates_remote_and_https(control, tmp_path, monkeypatch):  # noqa: F811
    port, headers = control
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    _write_key()
    before = _remote()
    assert before["enabled"] is False and before["tls"] is False

    monkeypatch.setattr(cc.APP, "lookup_mesh_bind_ipv4", lambda timeout=cc.MESH_BIND_IP_TIMEOUT: (MESH_IP, None))

    def fake_cert(host):
        assert host == MESH_IP
        _cert(tmp_path / "data" / "server" / "tls")
        return True, None

    monkeypatch.setattr(cc.APP, "ensure_gateway_tls_cert", fake_cert)
    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, headers)
    body = json.loads(raw)
    assert status == 200, raw
    assert body["ok"] is True
    assert body["bind"] == MESH_IP and body["tls"] is True
    assert body["remote"] == {"enabled": True, "bind": MESH_IP, "port": before["port"], "tls": True}
    assert body.get("fingerprint_sha256")
    dumped = raw.decode()
    assert "BEGIN " not in dumped and "PRIVATE" not in dumped and "api_key" not in dumped
    assert _remote() == body["remote"]
    cert = tmp_path / "data" / "server" / "tls" / "cert.pem"
    assert cert.is_file()
    key_text = (tmp_path / "data" / "server" / "tls" / "key.pem").read_text()
    assert key_text not in dumped


def test_ensure_tls_cert_skips_helper_when_certificate_already_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp_path / "cc.token"))
    _cert(tmp_path / "data" / "server" / "tls")
    ran = []

    def boom(*a, **k):
        ran.append(a)
        raise AssertionError("victor-tls-cert should not run when cert.pem already exists")

    monkeypatch.setattr(cc.subprocess, "run", boom)
    ok, err = cc.App().ensure_gateway_tls_cert(MESH_IP)
    assert ok is True and err is None and ran == []


def test_mesh_down_missing_or_non_mesh_ip_does_not_mutate(control, tmp_path, monkeypatch):  # noqa: F811
    port, headers = control
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    _write_key()
    before = _remote()

    cases = [
        (None, "Victorious Mesh is not installed on this PC. Join Mesh first, then try again."),
        (None, "Victorious Mesh is not running. Start Mesh, then try again."),
        (None, "Victorious Mesh has no 100.64.0.0/10 address yet. Wait until Mesh is connected, then try again."),
        ("192.168.1.20", None),
        ("8.8.8.8", None),
    ]
    for ip, err in cases:
        monkeypatch.setattr(cc.APP, "lookup_mesh_bind_ipv4", lambda timeout=cc.MESH_BIND_IP_TIMEOUT, ip=ip, err=err: (ip, err))
        status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, headers)
        body = json.loads(raw)
        assert status == 409, raw
        assert body["ok"] is False and body.get("error")
        assert _remote() == before
        assert not (tmp_path / "data" / "server" / "tls" / "cert.pem").exists()


def test_tls_cert_failure_does_not_leave_half_applied_state(control, tmp_path, monkeypatch):  # noqa: F811
    port, headers = control
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    _write_key()
    before = _remote()
    monkeypatch.setattr(cc.APP, "lookup_mesh_bind_ipv4", lambda timeout=cc.MESH_BIND_IP_TIMEOUT: (MESH_IP, None))
    monkeypatch.setattr(cc.APP, "ensure_gateway_tls_cert",
                        lambda host: (False, "TLS certificate generation failed. Remote access was left unchanged."))
    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, headers)
    body = json.loads(raw)
    assert status == 400, raw
    assert body["ok"] is False and "left unchanged" in body["error"]
    assert _remote() == before
    assert _remote()["enabled"] is False and _remote()["tls"] is False and _remote()["bind"] == "127.0.0.1"


def test_mesh_bind_requires_api_key_without_mutating(control, tmp_path, monkeypatch):  # noqa: F811
    port, headers = control
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    before = _remote()
    monkeypatch.setattr(cc.APP, "lookup_mesh_bind_ipv4", lambda timeout=cc.MESH_BIND_IP_TIMEOUT: (MESH_IP, None))
    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, headers)
    assert status == 400, raw
    assert b"API key" in raw
    assert _remote() == before


def test_mesh_bind_rejects_missing_token_and_non_loopback_host(control, tmp_path, monkeypatch):  # noqa: F811
    port, headers = control
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    _write_key()
    before = _remote()
    monkeypatch.setattr(cc.APP, "lookup_mesh_bind_ipv4", lambda timeout=cc.MESH_BIND_IP_TIMEOUT: (MESH_IP, None))

    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, {})
    assert status == 401, raw
    assert _remote() == before

    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, {"X-Victor-Token": "wrong-token"})
    assert status == 401, raw
    assert _remote() == before

    bad_host = dict(headers)
    bad_host["Host"] = "evil.example"
    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, bad_host)
    assert status == 403, raw
    assert _remote() == before

    lan_host = dict(headers)
    lan_host["Host"] = "192.168.1.10:%d" % port
    status, raw = request(port, "POST", "/api/remote/mesh-bind", {}, lan_host)
    assert status == 403, raw
    assert _remote() == before
