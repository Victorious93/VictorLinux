"""Linux worker input/result artifacts through the real coordinator (TLS, SQLite, artifact store).

The "phone" here is tests/simworker.py: it speaks the real wire protocol but is not Android. These tests prove the
coordinator/Linux-worker artifact path and its checks, not Android behaviour.
"""
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from victorfleet import linux_artifacts as la
from victorfleet import linux_inference as li
from victorfleet import linux_worker as lw
from victorfleet.server import FleetService
from simworker import SimWorker
from test_linux_inference import MODEL, chat, fake_server

SHA = "a" * 64


def ref(name="in.txt", size=3, sha=SHA, artifact_id="art-0123456789abcdef"):
    return {"name": name, "size": size, "sha256": sha, "artifact_id": artifact_id, "from_job": "p.a"}


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.old = os.umask(0o077)
        self.addCleanup(os.umask, self.old)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_reference_rules(self):
        self.assertEqual(la.check_refs([ref()]), [ref()])
        bad = [[], "x", [ref()] * 2, [ref(name=n) for n in ("a", "b", "c", "d", "e", "f", "g", "h", "i")]]
        bad += [[ref(name=n)] for n in ("../x", "a/b", ".", "..", "", "x" * 129, "a b", "nul\x00")]
        bad += [[ref(sha="A" * 64)], [ref(sha="a" * 63)], [ref(size=-1)], [ref(size=la.MAX_INPUT_BYTES + 1)],
                [ref(size=True)], [ref(artifact_id="../../etc")], [ref(artifact_id="a/b")],
                [ref(name=f"f{i}", size=la.MAX_INPUT_BYTES) for i in range(5)]]          # 80 MiB total
        for refs in bad:
            with self.assertRaises(la.ArtifactError, msg=str(refs)[:80]):
                la.check_refs(refs)

    def test_write_verified_keeps_only_matching_bytes(self):
        d = la.fresh_attempt_dir(self.root, "p.a", 1)
        data = b"abc"
        la.write_verified(d, "ok", [data], 3, hashlib.sha256(data).hexdigest())
        self.assertEqual((d / "ok").read_bytes(), data)
        self.assertEqual(oct((d / "ok").stat().st_mode & 0o777), "0o600")
        for chunks, size in (([b"abd"], 3), ([b"ab"], 3), ([b"abcd"], 3)):
            with self.assertRaises(la.ArtifactError):
                la.write_verified(d, "bad", chunks, size, hashlib.sha256(data).hexdigest())
            self.assertFalse((d / "bad").exists())

        def interrupted():
            yield b"a"
            raise lw.ConnectionLost("gone")
        with self.assertRaises(lw.ConnectionLost):
            la.write_verified(d, "cut", interrupted(), 3, hashlib.sha256(data).hexdigest())
        self.assertFalse((d / "cut").exists())                 # no partial file survives
        (d / "planted").symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            la.write_verified(d, "planted", [data], 3, hashlib.sha256(data).hexdigest())

    def test_read_staged_refuses_links_and_oversize(self):
        d = la.fresh_attempt_dir(self.root, "p.a", 1)
        (d / "a").write_bytes(b"hello")
        self.assertEqual(la.read_staged(d, "a", 10), b"hello")
        (d / "link").symlink_to(d / "a")
        os.link(d / "a", d / "hard")
        for name, limit in (("link", 10), ("hard", 10), ("a", 4), ("missing", 10), ("../a", 10)):
            with self.assertRaises((la.ArtifactError, OSError), msg=name):
                la.read_staged(d, name, limit)

    def test_staging_is_private_and_fresh(self):
        d = la.fresh_attempt_dir(self.root, "p.a", 1)
        (d / "stale").write_bytes(b"old")
        d2 = la.fresh_attempt_dir(self.root, "p.a", 1)
        self.assertEqual(d, d2)
        self.assertEqual(list(d2.iterdir()), [])                # an interrupted staging is never reused
        self.assertEqual(oct(la.staging_root(self.root).stat().st_mode & 0o777), "0o700")
        la.discard_all(self.root)
        evil = self.root / "outside"
        evil.mkdir()
        la.staging_root(self.root).symlink_to(evil)
        with self.assertRaises(la.ArtifactError):
            la.fresh_attempt_dir(self.root, "p.a", 1)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.old = os.umask(0o077)
        self.addCleanup(os.umask, self.old)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": False}).start()
        self.addCleanup(self.svc.stop)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.journals = []
        self.addCleanup(lambda: [j.close() for j in self.journals])

    def linux(self, name, policy=None):
        j = lw.Journal(self.root / name)
        self.journals.append(j)
        did = lw.enroll(j, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        w = lw.Worker(j, lw.Transport(self.url, self.svc.fingerprint, j.identity()["credential"]), did, None, policy)
        w.cycle()
        return w

    def phone(self, name, ops):
        w = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, name, ops={o: {"available": True} for o in ops})
        st, body = w.enroll(self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(st, 200, body)
        w.hello()
        return w

    def job(self, pid, key):
        return self.svc.store.one("SELECT * FROM jobs WHERE id=?", (f"{pid}.{key}",))

    def drive(self, workers, pred, n=80):
        for _ in range(n):
            self.svc.coord.tick()
            for w in workers:
                w.cycle()
            if pred():
                return True
            time.sleep(0.05)
        return False

    def phone_produces(self, phone, data):
        phone.exchange()
        for m in phone.take("assignment"):
            a = m["payload"]
            phone.exchange([phone.msg("ack", {"job_id": a["job_id"], "attempt": a["attempt"]})])
            st, body, sha = phone.upload(a["job_id"], a["attempt"], "output", data)
            self.assertEqual(st, 200, body)
            phone.exchange([phone.msg("complete", {"job_id": a["job_id"], "attempt": a["attempt"], "result": {},
                                                   "artifacts": [{"name": "output", "size": len(data), "sha256": sha}]})])
            return True
        return False

    def test_phone_output_hashed_by_linux_worker(self):
        phone = self.phone("phone", ["produce"])
        pc = self.linux("pc")
        data = b"PHONE-RESULT-" + os.urandom(64)
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "produce", "op": "produce", "args": {}, "device": phone.device_id},
            {"key": "check", "op": lw.HASH_INPUT, "args": {"name": "output"}, "deps": ["produce"],
             "inputs": [{"job": "produce", "name": "output"}], "device": pc.device}]})
        self.svc.coord.tick()
        self.assertTrue(self.phone_produces(phone, data))
        self.assertTrue(self.drive([pc], lambda: self.job(pid, "check")["state"] == "succeeded"))
        result = json.loads(self.job(pid, "check")["result_json"])
        self.assertEqual(result, {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "name": "output"})
        self.assertFalse(any(la.staging_root(pc.j.path).iterdir()))      # staged copy removed after the result

    def test_linux_inference_output_consumed_by_phone_and_linux(self):
        srv, url = fake_server(self)
        pc1 = self.linux("pc1", li.Policy(url, MODEL))
        pc2 = self.linux("pc2", li.Policy(url, MODEL))
        phone = self.phone("phone", ["consume"])
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "draft", "op": li.OP, "args": chat("write", save_output=True), "device": pc1.device},
            {"key": "review", "op": li.OP, "args": chat("review it", input="output"), "deps": ["draft"],
             "inputs": [{"job": "draft", "name": "output"}], "device": pc2.device},
            {"key": "read", "op": "consume", "args": {}, "deps": ["draft"],
             "inputs": [{"job": "draft", "name": "output"}], "device": phone.device_id}]})
        self.assertTrue(self.drive([pc1, pc2], lambda: self.job(pid, "review")["state"] == "succeeded"))
        draft = json.loads(self.job(pid, "draft")["result_json"])["text"]
        sent = srv.requests[-1]["body"]["messages"]
        self.assertEqual(sent, [{"role": "user", "content": li.DOCUMENT_PREFIX + draft},
                                {"role": "user", "content": "review it"}])
        phone.exchange()
        asg = phone.take("assignment")[0]["payload"]
        st, data = phone.download(asg["inputs"][0]["artifact_id"])
        self.assertEqual((st, data), (200, draft.encode()))

    def test_unauthorized_or_mismatched_download_is_refused(self):
        phone = self.phone("phone", ["produce"])
        pc, other = self.linux("pc"), self.linux("other")
        data = b"secret-ish"
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "produce", "op": "produce", "args": {}, "device": phone.device_id},
            {"key": "check", "op": lw.HASH_INPUT, "args": {"name": "output"}, "deps": ["produce"],
             "inputs": [{"job": "produce", "name": "output"}], "device": pc.device}]})
        self.svc.coord.tick()
        self.assertTrue(self.phone_produces(phone, data))
        art = self.svc.store.one("SELECT * FROM artifacts WHERE job_id=?", (f"{pid}.produce",))
        good = {"name": "output", "size": art["size"], "sha256": art["sha256"], "artifact_id": art["id"]}
        d = la.fresh_attempt_dir(other.j.path, "x.y", 1)
        with self.assertRaisesRegex(lw.WorkerError, "HTTP 400"):          # no assignment lists it for this worker
            other.transport.download(good, d)
        self.assertEqual(list(d.iterdir()), [])
        self.svc.coord.tick()
        pc.cycle()                                                        # pc now holds the assignment
        d = la.fresh_attempt_dir(pc.j.path, "x.y", 1)
        with self.assertRaises(la.ArtifactError):                        # assignment and served file disagree
            pc.transport.download(dict(good, sha256="b" * 64), d)
        self.assertEqual(list(d.iterdir()), [])

    def test_inputs_refused_for_operations_that_do_not_take_them(self):
        phone = self.phone("phone", ["produce"])
        pc = self.linux("pc")
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "produce", "op": "produce", "args": {}, "device": phone.device_id},
            {"key": "hash", "op": "linux.hash_text", "args": {"text": "x"}, "deps": ["produce"],
             "inputs": [{"job": "produce", "name": "output"}], "device": pc.device, "max_attempts": 1}]})
        self.svc.coord.tick()
        self.assertTrue(self.phone_produces(phone, b"data"))
        self.assertTrue(self.drive([pc], lambda: self.job(pid, "hash")["state"] == "failed"))
        self.assertFalse(la.staging_root(pc.j.path).exists() and any(la.staging_root(pc.j.path).iterdir()))


if __name__ == "__main__":
    unittest.main()
