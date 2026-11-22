"""The Arch and Debian editions ship the same phone/microphone tooling; a one-sided edit is a bug."""
import pathlib
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
A = ROOT / "airootfs" / "usr"
D = ROOT / "debian-edition" / "config" / "includes.chroot_after_packages" / "usr"
FILES = [f"local/lib/victorlinux/{m}.py" for m in ("victormic", "victorvoice", "victorptt", "victorpttctl", "victorscreens", "victordispatch",
                                                    "victordash", "victorphone", "pcread", "victormicgui", "victorexposure")] + \
        [f"local/bin/{b}" for b in ("victor-mic", "victor-pc", "victor-ptt", "victor-phone", "victor-phone-gui", "victor-phone-headless", "victor-phone-dashboard", "victor-exposure")] + \
        ["share/applications/victor-phone.desktop", "share/applications/victor-phone-dashboard.desktop"]


@pytest.mark.parametrize("rel", FILES)
def test_editions_are_identical(rel):
    a, d = A / rel, D / rel
    assert a.exists() and d.exists(), f"{rel} must exist in both editions"
    assert a.read_bytes() == d.read_bytes(), f"{rel} differs between the Arch and Debian editions"
    assert (a.stat().st_mode & 0o111) == (d.stat().st_mode & 0o111), f"{rel}: executable bit differs"
