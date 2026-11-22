import subprocess
import victorexposure as ve

SS = """tcp   LISTEN 0      128          0.0.0.0:5555       0.0.0.0:*
tcp   LISTEN 0      128        127.0.0.1:5037       0.0.0.0:*
tcp   LISTEN 0      128             [::]:8472          [::]:*
tcp   LISTEN 0      128    192.168.1.20:47821      0.0.0.0:*
tcp   LISTEN 0      128    100.101.5.6:21118       0.0.0.0:*
tcp   LISTEN 0      128     8.8.4.4:8473       0.0.0.0:*
tcp   LISTEN 0      128    8.8.4.4:22         0.0.0.0:*
tcp   LISTEN 0      128             [::1]:18099        [::]:*
udp   UNCONN 0      0        127.0.0.53%lo:53         0.0.0.0:*
tcp   LISTEN 0      128                 *:21114            *:*
"""


def test_parse_handles_v4_v6_wildcard_and_zone():
    ls = ve.parse_ss(SS)
    assert (ls[0].addr, ls[0].port) == ("0.0.0.0", 5555) and (ls[2].addr, ls[2].port) == ("::", 8472)
    assert any(l.addr == "127.0.0.53" and l.port == 53 for l in ls) and any(l.addr == "*" and l.port == 21114 for l in ls)


def test_scopes():
    assert [ve.scope_of(a) for a in ("127.0.0.1", "::1", "192.168.1.2", "10.0.0.1", "100.101.5.6", "fd00::1", "fe80::1", "0.0.0.0", "::", "*", "8.8.4.4", "8.8.8.8", "203.0.113.9", "198.18.0.1", "::ffff:192.168.1.5", "garbage")] == \
        ["loopback", "loopback", "private", "private", "private", "private", "private", "wildcard", "wildcard", "wildcard", "public", "public", "public", "public", "private", "public"]


def test_findings_flag_only_sensitive_ports_reachable_beyond_the_machine():
    f = {(x.port, x.scope): x for x in ve.analyse(ve.parse_ss(SS))}
    assert f[(5555, "wildcard")].severity == "bad"
    assert f[(8472, "wildcard")].severity == "bad"
    assert f[(21114, "wildcard")].severity == "bad"
    assert f[(8473, "public")].severity == "bad"                 # warn-level port becomes bad on a public address
    assert (5037, "loopback") not in f and not any(k[0] == 5037 for k in f)      # loopback adb server is fine
    assert not any(k[0] in (47821, 21118, 18099, 22, 53) for k in f)             # LAN/VPN/loopback binds and non-sensitive ports are fine
    assert ve.analyse(ve.parse_ss(SS))[0].severity == "bad"


def test_clean_machine_report_and_limits_are_stated():
    assert "No ADB or admin listener" in ve.report([])
    assert "cannot see your router" in ve.report(ve.analyse(ve.parse_ss(SS)))


def test_read_listeners_uses_ss_only():
    seen = []
    ls = ve.read_listeners(lambda argv: seen.append(argv) or subprocess.CompletedProcess(argv, 0, SS, ""))
    assert seen == [["ss", "-H", "-lntu"]] and len(ls) == 10
