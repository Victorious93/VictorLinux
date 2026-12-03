"""Build-time downloads that are not git commits must be compared with a SHA-256 pinned in the repo."""
import configparser
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _cfg():
    c = configparser.ConfigParser()
    c.read(os.path.join(ROOT, ".ci", "options.ini"))
    return c


def test_pins_exist_and_look_like_sha256():
    c = _cfg()
    for key in ("llama_ui", "nvidia_pstated", "rustdeskv_arch"):
        assert re.fullmatch(r"[0-9a-f]{64}", c["checksums"][key]), key


def test_prepare_sources_compares_every_download_with_its_pin():
    s = open(os.path.join(ROOT, "scripts", "prepare-sources.sh")).read()
    assert "opt checksums llama_ui" in s and "opt checksums nvidia_pstated" in s
    # the old behaviour (hash computed after download and just recorded) must not come back
    assert 'sha256sum "$dest/nvidia-pstated" | awk' not in s.replace('got_ps=$(sha256sum "$dest/nvidia-pstated" | awk', "")
    assert s.index("opt checksums nvidia_pstated") < s.index('chmod +x "$dest/nvidia-pstated"')


def test_checksums_section_does_not_break_the_profile_renderer():
    src = open(os.path.join(ROOT, ".ci", "configure.py")).read()
    assert '("repositories", "revisions", "files", "build")' in src      # only named sections are read


# F-16: optional packs must not install whatever upstream serves on build day.
SCRIPTS = os.path.join(ROOT, "airootfs", "root", "customize_airootfs", "scripts")


def _script(name):
    return open(os.path.join(SCRIPTS, name)).read()


def test_comfyui_tag_is_checked_against_a_pinned_commit():
    c = _cfg()
    assert re.fullmatch(r"[0-9a-f]{40}", c["revisions"]["comfyui_commit"])
    s = _script("1000-comfyui.sh.jinja2")
    assert "revisions.comfyui_commit" in s and "git rev-parse HEAD" in s
    # the check runs before anything from the checkout is executed or installed
    assert s.index("revisions.comfyui_commit") < s.index("pip3 install")


def test_sillytavern_is_version_and_digest_pinned():
    c = _cfg()
    assert re.fullmatch(r"\d+\.\d+\.\d+", c["revisions"]["sillytavern"])
    assert re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", c["revisions"]["sillytavern_integrity"])
    s = _script("1000-sillytavern.sh.jinja2")
    assert "npm install --global sillytavern\n" not in s           # the unpinned install must not come back
    assert "revisions.sillytavern_integrity" in s
    assert s.index("revisions.sillytavern_integrity") < s.index("npm install --global")
    assert 'npm install --global "$st_tgz"' in s                     # installs the verified file, not a fresh lookup


def test_invokeai_is_version_pinned():
    c = _cfg()
    assert re.fullmatch(r"\d+\.\d+\.\d+", c["revisions"]["invokeai"])
    assert "InvokeAI=={{ revisions.invokeai }}" in _script("1000-invokeai.sh.jinja2")
