"""Pure checks for opt-in encrypted VICTORDATA. No cryptsetup and no devices.

The loopback tests that actually format a LUKS volume live in test_victordatacrypt_loop.py.
"""
import hashlib
import importlib.util
import json
import os

import pytest

import victordatacrypt as vdc

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
ARCH = os.path.join(REPO, "airootfs", "usr", "local", "lib", "victorlinux", "victordatacrypt.py")
DEBIAN = os.path.join(REPO, "debian-edition", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux", "victordatacrypt.py")
HOOK_ARCH = os.path.join(REPO, "airootfs", "usr", "local", "lib", "victorlinux", "victordata-hook")
HOOK_DEBIAN = os.path.join(REPO, "debian-edition", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux", "victordata-hook")


def test_both_editions_ship_the_same_helper_and_hook():
    assert hashlib.sha256(open(ARCH, "rb").read()).hexdigest() == hashlib.sha256(open(DEBIAN, "rb").read()).hexdigest()
    assert hashlib.sha256(open(HOOK_ARCH, "rb").read()).hexdigest() == hashlib.sha256(open(HOOK_DEBIAN, "rb").read()).hexdigest()


def test_confirmation_names_the_device_exactly():
    assert vdc.confirm_token("/dev/sdb3") == "ENCRYPT /dev/sdb3"
    vdc.check_confirmation("ENCRYPT /dev/sdb3", "/dev/sdb3")
    with pytest.raises(vdc.CryptError):
        vdc.check_confirmation("ENCRYPT /dev/sdb3", "/dev/sdc3")
    with pytest.raises(vdc.CryptError):
        vdc.check_confirmation("yes", "/dev/sdb3")
    with pytest.raises(vdc.CryptError):
        vdc.check_device_path("/dev/../etc/passwd")
    with pytest.raises(vdc.CryptError):
        vdc.check_device_path("sdb3")


def test_passphrase_policy_never_echoes_the_secret():
    secret = "correct horse battery"
    vdc.check_passphrase(secret, secret)
    with pytest.raises(vdc.CryptError) as short:
        vdc.check_passphrase("short")
    with pytest.raises(vdc.CryptError) as mismatch:
        vdc.check_passphrase(secret, secret + "x")
    assert secret not in str(short.value) and secret not in str(mismatch.value)
    with pytest.raises(vdc.CryptError):
        vdc.check_passphrase("VICTORDATA")
    with pytest.raises(vdc.CryptError):
        vdc.check_passphrase("line\nbreak-ok")


def test_argon2id_is_selected_when_cryptsetup_advertises_it():
    assert vdc.pbkdf_from_help("PBKDF algorithm (for LUKS2): argon2i, argon2id, pbkdf2") == "argon2id"
    assert vdc.pbkdf_from_help("old cryptsetup without that kdf") == "pbkdf2"
    cmd = vdc.format_cmd("/dev/sdb3", "argon2id")
    assert cmd[:6] == ["cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2", "--pbkdf"]
    assert "argon2id" in cmd and "--key-file" in cmd and "-" in cmd
    assert "/dev/sdb3" == cmd[-1]


def test_only_labelled_luks_volumes_are_candidates():
    nodes = [
        {"name": "sdb3", "path": "/dev/sdb3", "type": "part", "fstype": "crypto_LUKS", "label": "VICTORDATA",
         "uuid": "L1", "size": 100, "children": []},
        {"name": "sdc1", "path": "/dev/sdc1", "type": "part", "fstype": "crypto_LUKS", "label": "HOME",
         "partlabel": "", "uuid": "L2", "size": 100, "children": []},
        {"name": "sdd1", "path": "/dev/sdd1", "type": "part", "fstype": "ext4", "label": "VICTORDATA",
         "uuid": "E1", "size": 100, "children": []},
        {"name": "sde1", "path": "/dev/sde1", "type": "part", "fstype": "crypto_LUKS", "label": "",
         "partlabel": "TORIDATA", "uuid": "L3", "size": 50, "children": [{"name": "x", "path": "/dev/mapper/x", "type": "crypt"}]},
    ]
    flat = []
    for n in nodes:
        d = dict(n)
        d["_parent"] = None
        flat.append(d)
        for c in n.get("children") or []:
            child = dict(c)
            child["_parent"] = d
            flat.append(child)
    found = {c["path"]: c for c in vdc.encrypted_candidates(flat)}
    assert set(found) == {"/dev/sdb3", "/dev/sde1"}
    assert found["/dev/sde1"]["open"] is True
    assert found["/dev/sdb3"]["open"] is False


def test_skip_is_a_temporary_session_and_plain_drives_are_untouched():
    action, msg = vdc.fallback_decision(
        [{"path": "/dev/sdb3"}], {"state": "skipped"})
    assert action == "session" and "TEMPORARY SESSION" in msg and "skipped" in msg
    assert vdc.fallback_decision([{"path": "/dev/sdb3"}], {"state": "timeout"})[0] == "session"
    assert vdc.fallback_decision([{"path": "/dev/sdb3"}], {"state": "failed"})[0] == "session"
    assert vdc.fallback_decision([{"path": "/dev/sdb3"}], {})[0] == "locked"
    assert vdc.fallback_decision([], {"state": "skipped"}) == (None, None)


def test_state_file_drops_anything_that_is_not_a_status_field(tmp_path, monkeypatch):
    monkeypatch.setattr(vdc, "STATE", str(tmp_path / "datacrypt.json"))
    monkeypatch.setattr(vdc, "RUN", str(tmp_path))
    secret = "correct horse battery"
    vdc.write_state(state="skipped", device="/dev/sdb3", passphrase=secret, message="Temporary session")
    raw = (tmp_path / "datacrypt.json").read_text()
    saved = json.loads(raw)
    assert secret not in raw
    assert "passphrase" not in saved
    assert saved["state"] == "skipped" and saved["message"] == "Temporary session"


def test_debian_stick_writer_refuses_a_confirmation_that_does_not_name_the_device():
    path = os.path.join(REPO, "debian-edition", "scripts", "provision-usb.py")
    spec = importlib.util.spec_from_file_location("prov_usb_encrypt", path)
    prov = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prov)
    with pytest.raises(SystemExit) as err:
        prov.approve_encryption("/dev/sdb", "yes", None)
    text = str(err.value)
    assert "ENCRYPT /dev/sdb" in text and "Nothing written" in text


def test_boot_hook_pipes_the_secret_and_does_not_write_it():
    text = open(HOOK_ARCH).read()
    assert 'printf \'%s\' "$phrase" | cryptsetup open --type luks2 --key-file -' in text
    assert "victordata\\.timeout" in text
    for line in text.splitlines():
        if "write_state" in line:
            assert "$phrase" not in line
    assert text.count("unset phrase") >= 4
