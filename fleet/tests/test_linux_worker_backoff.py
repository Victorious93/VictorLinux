"""Linux worker reconnect backoff: an unreachable coordinator is retried with a bounded, growing delay;
anything else still stops the loop. Pure timing logic with a fake worker and a fake sleep; no network."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_worker as lw


class FakeWorker:
    def __init__(self, script):
        self.script, self.cycles = list(script), 0

    def cycle(self):
        self.cycles += 1
        step = self.script.pop(0)
        if step == "lost":
            raise lw.ConnectionLost("down")
        if step == "revoked":
            raise lw.WorkerError("revoked")


class BackoffTest(unittest.TestCase):
    def test_doubles_up_to_the_cap_without_jitter(self):
        b = lw.Backoff(base=5, cap=60, jitter=0, rand=lambda: 0)
        self.assertEqual([b.failure() for _ in range(6)], [5, 10, 20, 40, 60, 60])

    def test_success_starts_again_from_base(self):
        b = lw.Backoff(base=5, cap=60, jitter=0, rand=lambda: 0)
        b.failure(); b.failure()
        b.success()
        self.assertEqual(b.failure(), 5)

    def test_jitter_only_shortens_and_stays_in_bounds(self):
        low = lw.Backoff(base=10, cap=100, jitter=0.2, rand=lambda: 0)
        high = lw.Backoff(base=10, cap=100, jitter=0.2, rand=lambda: 0.999999)
        for _ in range(12):
            d_low, d_high = low.failure(), high.failure()
            self.assertLessEqual(d_low, 100)
            self.assertGreaterEqual(d_high, 0.8 * min(100, d_low))
            self.assertLessEqual(d_high, d_low)
        self.assertEqual(low.failure(), 100)

    def test_many_failures_never_overflow_or_exceed_the_cap(self):
        b = lw.Backoff(base=5, cap=300, jitter=0, rand=lambda: 0)
        self.assertEqual({b.failure() for _ in range(5000)} - {5, 10, 20, 40, 80, 160, 300}, set())

    def test_refuses_nonsense_settings(self):
        for kw in ({"base": 0}, {"base": -1}, {"base": 10, "cap": 5}, {"jitter": 1}, {"jitter": -0.1}):
            with self.assertRaises(ValueError, msg=str(kw)):
                lw.Backoff(**kw)


class RunForeverTest(unittest.TestCase):
    def run_loop(self, script, **kw):
        w, waits = FakeWorker(script), []
        left = [len(script)]

        def keep_going():
            left[0] -= 1
            return left[0] >= 0
        b = lw.Backoff(base=5, cap=60, jitter=0, rand=lambda: 0)
        lw.run_forever(w, sleep=waits.append, backoff=b, keep_going=keep_going, **kw)
        return w, waits

    def test_waits_grow_while_down_and_reset_after_a_good_cycle(self):
        w, waits = self.run_loop(["lost", "lost", "lost", "ok", "lost"])
        self.assertEqual((w.cycles, waits), (5, [5, 10, 20, 5]))

    def test_a_good_cycle_does_not_sleep(self):
        _, waits = self.run_loop(["ok", "ok", "ok"])
        self.assertEqual(waits, [])

    def test_other_errors_still_end_the_loop_and_are_not_retried(self):
        w = FakeWorker(["lost", "revoked", "ok"])
        waits = []
        with self.assertRaisesRegex(lw.WorkerError, "revoked"):
            lw.run_forever(w, sleep=waits.append, backoff=lw.Backoff(jitter=0, rand=lambda: 0))
        self.assertEqual((w.cycles, waits), (2, [5]))

    def test_default_first_wait_is_close_to_the_old_five_seconds(self):
        w, waits = FakeWorker(["lost", "ok"]), []
        n = [2]

        def keep_going():
            n[0] -= 1
            return n[0] >= 0
        lw.run_forever(w, sleep=waits.append, keep_going=keep_going)
        self.assertEqual(len(waits), 1)
        self.assertTrue(4.0 <= waits[0] <= 5.0, waits)


if __name__ == "__main__":
    unittest.main()
