#!/usr/bin/env python3
"""Measure what three simultaneous phone streams cost the PC.  Usage:
    bench_streams.py mic  [--seconds 20]                      3 real-time VMIC1 microphone streams into a real `victor-mic serve`
    xvfb-run -a bench_streams.py dash [--seconds 20] [--low-load] [--noise]   3-tile dashboard polling a FAKE adb (PNG 1080x2400)
CPU is percent of ONE core (utime+stime from /proc); RSS is resident memory. These numbers are for THIS machine, Python and a
synthetic source: the dashboard bench uses a fake adb, so it excludes real adb/USB cost, and `scrcpy` windows are not measured at all."""
import argparse, json, os, platform, resource, socket, ssl, struct, subprocess, sys, tempfile, threading, time, zlib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIB = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
CLK = os.sysconf("SC_CLK_TCK")


def proc_cpu_s(pid):
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / CLK


def proc_rss_mb(pid):
    for l in open(f"/proc/{pid}/status"):
        if l.startswith("VmRSS"):
            return int(l.split()[1]) / 1024
    return 0.0


def host():
    mem = int(open("/proc/meminfo").readline().split()[1]) // 1024
    return {"cpus": os.cpu_count(), "mem_mb": mem, "python": platform.python_version()}


def bench_mic(seconds):
    import victormic as vm
    tmp = tempfile.mkdtemp(prefix="bench-mic-")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    env = dict(os.environ, XDG_CONFIG_HOME=tmp, XDG_RUNTIME_DIR=tmp, VICTORFLEET_LIB=os.path.join(ROOT, "fleet"), PYTHONPATH="")
    argv = [sys.executable, os.path.join(ROOT, "airootfs/usr/local/bin/victor-mic"), "serve", "--bind", "127.0.0.1", "--port", str(port),
            "--tls-dir", os.path.join(tmp, "tls"), "--seconds", str(seconds + 8)]
    for i in range(3):
        argv += ["--offer", f"P{i}:p{i}:droidcommand"]
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
    offers = [p.stdout.readline().strip().split(";") for _ in range(3)]
    time.sleep(0.5)
    cpu0 = proc_cpu_s(p.pid)
    stop = time.time() + seconds
    sent = [0, 0, 0]

    def client(i):
        o = offers[i]
        ses = vm.PhoneSession(o[3], o[6], f"P{i}", o[7], o[5], bytes.fromhex(o[4]), float(o[9]), True, "sharing", time.time())
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE   # load test: pin check is tested elsewhere
        sock = ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=10), server_hostname="127.0.0.1")
        vm.client_hello(sock, ses)
        pcm = struct.pack("<320h", *[int(8000 * ((k % 40) - 20) / 20) for k in range(320)])
        seq, nxt = 0, time.time()
        while time.time() < stop:
            sock.sendall(vm.audio_frame(seq, pcm)); seq += 1; sent[i] = seq
            nxt += 0.02
            time.sleep(max(0, nxt - time.time()))
        sock.close()
    ths = [threading.Thread(target=client, args=(i,)) for i in range(3)]
    t0 = time.time(); [t.start() for t in ths]
    peak = 0.0
    while any(t.is_alive() for t in ths):
        peak = max(peak, proc_rss_mb(p.pid)); time.sleep(0.5)
    wall = time.time() - t0
    cpu = proc_cpu_s(p.pid) - cpu0
    p.terminate()
    return {"streams": 3, "seconds": round(wall, 1), "frames_sent": sent, "receiver_cpu_pct_of_one_core": round(100 * cpu / wall, 1),
            "receiver_peak_rss_mb": round(peak, 1), **host()}


def png(w, h, noise):
    import random
    rnd = random.Random(1)
    rows = []
    for y in range(h):
        if noise:   # worst case: incompressible rows (photo-like)
            rows.append(b"\x00" + rnd.randbytes(w * 3))
        else:       # best case: smooth gradient
            rows.append(b"\x00" + bytes([y * 255 // h]) * 3 * w)
    raw = b"".join(rows)
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b"")


def bench_dash(seconds, low_load, noise):
    d = tempfile.mkdtemp(prefix="bench-dash-")
    os.makedirs(os.path.join(d, "bin"))
    open(os.path.join(d, "bin", "adb"), "w").write('#!/bin/sh\n[ "$1" = "-s" ] || exit 0\ns="$2"; shift 2\ncase "$1" in exec-out) cat "$FAKE_ADB_DIR/$s.png";; esac\n')
    os.chmod(os.path.join(d, "bin", "adb"), 0o755)
    data = png(1080, 2400, noise)
    for s in ("S1", "S2", "S3"):
        open(os.path.join(d, f"{s}.png"), "wb").write(data)
    os.environ["PATH"] = os.path.join(d, "bin") + os.pathsep + os.environ["PATH"]
    os.environ["FAKE_ADB_DIR"] = d
    import victordash
    win = victordash.open_dashboard(as_root=True, low_load=low_load, preload=[("S1", "A"), ("S2", "B"), ("S3", "C")])
    win.geometry("1280x800"); frames = 0
    t_end = time.time() + 6                                  # warm-up
    while time.time() < t_end: win.update(); time.sleep(0.01)
    c0, k0, t0 = time.process_time(), os.times().children_user + os.times().children_system, time.time()
    n0 = {s: 0 for s in "123"}
    t_end = time.time() + seconds
    while time.time() < t_end: win.update(); time.sleep(0.01)
    wall = time.time() - t0
    own = time.process_time() - c0
    kids = (os.times().children_user + os.times().children_system) - k0
    live = all(t.state == "live" for t in win._dash["core"].mgr.tiles)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    win.destroy()
    return {"tiles": 3, "profile": "low-load (2.0 s)" if low_load else "normal (0.7 s)", "png": "noise (worst case)" if noise else "gradient (best case)",
            "png_bytes": len(data), "all_tiles_live": live, "seconds": round(wall, 1), "gui_cpu_pct_of_one_core": round(100 * own / wall, 1),
            "fake_adb_children_cpu_pct": round(100 * kids / wall, 1), "peak_rss_mb": round(rss, 1), **host()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=["mic", "dash"]); ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--low-load", action="store_true"); ap.add_argument("--noise", action="store_true")
    a = ap.parse_args()
    print(json.dumps(bench_mic(a.seconds) if a.mode == "mic" else bench_dash(a.seconds, a.low_load, a.noise), indent=2))
