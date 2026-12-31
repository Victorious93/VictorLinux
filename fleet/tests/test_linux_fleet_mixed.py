"""Two real Linux Workers with different AI budgets enrolled on one real local coordinator (TLS + SQLite): placement by
budget and by capacity, concurrent jobs on distinct workers, a revoked worker, and an offline/online transition.
/proc/meminfo is patched per exchange and the model is a fake object, so this checks the wire and the scheduler, not real
memory or a real llama-server, and not a real network fault (offline is simulated by advancing the coordinator clock).
Every worker runs one job at a time (max_concurrent 1), so these tests do not exercise overcommit inside one worker."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_resources as lr
from victorfleet import linux_worker as lw
from victorfleet.protocol import ProtocolError
from victorfleet.server import FleetService

GIB = 1 << 30


class Model:
    model = "victor-local"

    def __init__(self):
        self.calls = 0
        self.down = False  # a model server that is unreachable: available() and complete() both refuse

    def available(self):
        if self.down:
            raise lw.local_inference.InferenceError("unavailable", "model server is down")

    def complete(self, prompt, max_tokens, seconds, cancelled):
        self.calls += 1
        if self.down:
            raise lw.local_inference.InferenceError("unavailable", "model server is down")
        return lw.local_inference.InferenceResult("ok", "stop", self.model)


class MixedLinuxFleet(Base):
    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.workers = {}
        self.avail = {}
        self.add("small", 4)   # 4 GiB available - 1 GiB headroom = 3 GiB AI budget
        self.add("large", 8)   # 7 GiB AI budget

    def add(self, name, avail_gib, ai_budget_mb=None):
        j = lw.Journal(Path(self.dir) / name)
        self.addCleanup(j.close)
        device = lw.enroll(j, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        w = lw.Worker(j, lw.Transport(self.url, self.svc.fingerprint, j.identity()["credential"]), device, model=Model(),
                      ai_budget_mb=ai_budget_mb)
        self.workers[name] = w
        self.avail[name] = avail_gib
        self.cycle(name)

    def cycle(self, name):
        gib = self.avail[name]
        with patch.object(lr, "read_meminfo", lambda: {"MemTotal": 16 * GIB, "MemAvailable": gib * GIB}):
            self.workers[name].cycle()

    def submit(self, need_gib):
        return self.plan([{"key": "run", "op": lw.INFERENCE_OP,
                           "args": {"model_id": "victor-local", "prompt": "hi", "estimated_bytes": need_gib * GIB}}],
                         auto_approve=True)

    def device_of(self, pid):
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))
        return row["device_id"] if row else None

    def test_budget_and_capacity_place_concurrent_jobs_on_distinct_workers(self):
        small, large = (self.workers[n].device for n in ("small", "large"))
        big = self.submit(6)
        self.tick()
        self.assertEqual(self.device_of(big), large)  # only the 7 GiB worker can hold it
        mid = self.submit(1)
        self.tick()
        self.assertEqual(self.device_of(mid), small)  # large is at capacity, so the other worker takes it
        third = self.submit(1)
        self.tick()
        self.assertEqual(self.job(third, "run")["state"], "queued")  # both workers hold a job
        self.assertIsNone(self.device_of(third))
        # The small worker finishes its job; its freed slot takes the queued one while large still holds `big`.
        for _ in range(5):
            self.cycle("small")
            if self.job(mid, "run")["state"] == "succeeded":
                break
        self.assertEqual(self.job(mid, "run")["state"], "succeeded")
        self.assertEqual(self.job(big, "run")["state"], "assigned")
        self.tick()
        self.assertEqual(self.device_of(third), small)
        for _ in range(5):
            self.cycle("large")
            self.cycle("small")
        for pid in (big, mid, third):
            self.assertEqual(self.job(pid, "run")["state"], "succeeded")
            self.assertEqual(json.loads(self.job(pid, "run")["result_json"])["output"], "ok")

    def test_revoked_worker_gets_nothing_and_a_job_only_it_could_hold_stays_queued(self):
        small, large = (self.workers[n].device for n in ("small", "large"))
        self.svc.coord.revoke_device(large)
        with self.assertRaises(lw.WorkerError):
            self.cycle("large")
        big = self.submit(6)
        fits = self.submit(1)
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "queued")
        self.assertIsNone(self.device_of(big))
        self.assertEqual(self.device_of(fits), small)
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE device_id=?", (large,)))

    def test_offline_worker_is_skipped_until_its_next_exchange(self):
        small = self.workers["small"].device
        self.svc.coord.revoke_device(self.workers["large"].device)
        self.tick(advance=60)  # past offline_after_s (45): no heartbeat from `small` for 60 s
        job = self.submit(1)
        self.tick()
        self.assertEqual(self.job(job, "run")["state"], "queued")
        self.assertIsNone(self.device_of(job))
        self.cycle("small")  # a real exchange marks it online again
        self.tick()
        self.assertEqual(self.device_of(job), small)
        for _ in range(5):
            self.cycle("small")
        self.assertEqual(self.job(job, "run")["state"], "succeeded")

    def test_queued_job_survives_a_coordinator_restart_and_runs_once_on_the_worker_that_fits(self):
        small, large = (self.workers[n].device for n in ("small", "large"))
        big = self.submit(6)  # queued, not yet placed
        self.assertEqual(self.job(big, "run")["state"], "queued")
        fp = self.svc.fingerprint
        self.svc.stop()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}).start()  # same state directory
        self.assertEqual(self.svc.fingerprint, fp)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        for name, w in self.workers.items():  # the workers keep their enrollment and pin; only the port changed
            w.transport = lw.Transport(self.url, fp, w.j.identity()["credential"])
        self.assertEqual(self.job(big, "run")["state"], "queued")
        for name in ("small", "large"):
            self.cycle(name)  # fresh heartbeats with their budgets
        self.svc.coord.tick()
        self.assertEqual(self.device_of(big), large)
        for _ in range(5):
            self.cycle("large")
            self.cycle("small")
        self.assertEqual(self.job(big, "run")["state"], "succeeded")
        self.assertEqual(json.loads(self.job(big, "run")["result_json"])["output"], "ok")
        rows = self.svc.store.q("SELECT device_id FROM attempts WHERE job_id=?", (f"{big}.run",))
        self.assertEqual([r["device_id"] for r in rows], [large])  # one attempt, never on the 3 GiB worker
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE device_id=?", (small,)))

    def test_owner_capped_worker_refuses_over_cap_job_while_larger_worker_accepts_it(self):
        # 8 GiB available would otherwise report 7 GiB; --ai-budget-mb 2048 holds this worker to 2 GiB.
        self.svc.coord.revoke_device(self.workers["small"].device)
        self.svc.coord.revoke_device(self.workers["large"].device)
        self.add("capped", 8, ai_budget_mb=2048)
        self.add("roomy", 8)
        capped, roomy = self.workers["capped"], self.workers["roomy"]
        with patch.object(lr, "read_meminfo", lambda: {"MemTotal": 16 * GIB, "MemAvailable": 8 * GIB}):
            capped_caps = lw.capabilities(model=Model(), cap_bytes=capped.ai_cap_bytes)
        self.assertEqual(capped.ai_cap_bytes, 2048 << 20)
        self.assertEqual(capped_caps["vos_resources"]["ai_budget_bytes"], 2048 << 20)
        over = self.submit(3)  # 3 GiB fits roomy (7 GiB) and not the 2 GiB owner cap
        self.tick()
        self.assertEqual(self.device_of(over), roomy.device)
        self.assertNotEqual(self.device_of(over), capped.device)
        self.svc.coord.revoke_device(roomy.device)
        refused = self.submit(3)
        self.tick()
        self.assertEqual(self.job(refused, "run")["state"], "queued")
        self.assertIsNone(self.device_of(refused))
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=? AND device_id=?",
                                            (f"{refused}.run", capped.device)))

    def test_coordinator_restart_with_two_leased_jobs_keeps_each_on_its_worker_and_runs_each_once(self):
        small, large = (self.workers[n].device for n in ("small", "large"))
        big = self.submit(6)
        mid = self.submit(1)
        self.tick()
        self.assertEqual(self.device_of(big), large)
        self.assertEqual(self.device_of(mid), small)
        self.assertEqual(self.job(big, "run")["state"], "assigned")
        self.assertEqual(self.job(mid, "run")["state"], "assigned")
        fp = self.svc.fingerprint
        self.svc.stop()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}).start()  # same state directory
        self.assertEqual(self.svc.fingerprint, fp)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        for w in self.workers.values():  # enrollment and pin are kept; only the port changed
            w.transport = lw.Transport(self.url, fp, w.j.identity()["credential"])
        # Neither lease moved across the restart.
        self.assertEqual(self.device_of(big), large)
        self.assertEqual(self.device_of(mid), small)
        for _ in range(6):
            self.cycle("large")
            self.cycle("small")
        for pid in (big, mid):
            self.assertEqual(self.job(pid, "run")["state"], "succeeded")
            self.assertEqual(json.loads(self.job(pid, "run")["result_json"])["output"], "ok")
        self.assertEqual(self.device_of(big), large)
        self.assertEqual(self.device_of(mid), small)
        # One execution per job: each worker's model ran exactly once, so nothing was replayed or run on the other worker.
        self.assertEqual(self.workers["large"].model.calls, 1)
        self.assertEqual(self.workers["small"].model.calls, 1)

    def test_model_server_down_on_one_worker_moves_placement_and_a_failed_run_is_not_replayed(self):
        small, large = (self.workers[n].device for n in ("small", "large"))
        now = [1000.0]
        with patch.object(lw.time, "monotonic", lambda: now[0]):
            # The worker armed its re-check from the real clock in setUp, so arm it against the fake clock here:
            # otherwise the test only passes on a machine whose monotonic clock happens to be small.
            self.workers["large"].next_model_check = now[0] + lw.MODEL_RECHECK_SECONDS
            self.cycle("large")  # a normal cycle before the re-check is due: nothing changes
            self.workers["large"].model.down = True
            now[0] += lw.MODEL_RECHECK_SECONDS
            self.cycle("large")  # the re-check sees the server down and announces it with a fresh hello
            self.cycle("large")
        self.assertFalse(self.workers["large"].inference_ready)
        # The 7 GiB worker is idle but announced no inference: a job both could hold goes to the 3 GiB worker.
        fits = self.submit(1)
        self.tick()
        self.assertEqual(self.device_of(fits), small)
        for _ in range(5):
            self.cycle("small")
        self.assertEqual(self.job(fits, "run")["state"], "succeeded")
        # A job only the large worker could hold stays queued with no attempt, instead of being sent to a dead model.
        big = self.submit(6)
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "queued")
        self.assertIsNone(self.device_of(big))
        self.assertEqual(self.workers["large"].model.calls, 0)

    def test_model_failing_mid_job_fails_the_job_once_and_is_not_moved_to_the_other_worker(self):
        job = self.submit(1)
        self.tick()
        holder = next(n for n, w in self.workers.items() if w.device == self.device_of(job))
        other = "small" if holder == "large" else "large"
        self.workers[holder].model.down = True  # the model dies after the assignment
        for _ in range(6):
            self.cycle(holder)
            self.cycle(other)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "failed")
        self.assertIn("executor_unavailable", row["result_json"] or row["error_json"] or "")
        rows = self.svc.store.q("SELECT device_id FROM attempts WHERE job_id=?", (f"{job}.run",))
        self.assertEqual([r["device_id"] for r in rows], [self.workers[holder].device])  # one attempt, never replayed
        self.assertEqual(self.workers[holder].model.calls, 1)
        self.assertEqual(self.workers[other].model.calls, 0)

    def test_active_plan_quota_refuses_the_extra_plan_and_leaves_running_work_alone(self):
        # The quota counts proposed/approved plans, whichever worker holds their jobs. A refused plan stores nothing and the
        # two running jobs finish on their own workers. Current behaviour, pinned as is: a plan whose jobs all succeeded is
        # still 'approved', so it keeps its slot until the owner cancels it (cancel_plan leaves the finished jobs alone).
        small, large = (self.workers[n].device for n in ("small", "large"))
        self.svc.coord.cfg["max_active_plans"] = 2
        big = self.submit(6)
        mid = self.submit(1)
        self.tick()
        self.assertEqual(self.device_of(big), large)
        self.assertEqual(self.device_of(mid), small)
        with self.assertRaises(ProtocolError) as refused:
            self.submit(1)
        self.assertEqual(refused.exception.code, "quota_exceeded")
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) c FROM plans")["c"], 2)
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) c FROM jobs")["c"], 2)
        for _ in range(5):
            self.cycle("large")
            self.cycle("small")
        for pid in (big, mid):
            self.assertEqual(self.job(pid, "run")["state"], "succeeded")
        with self.assertRaises(ProtocolError) as still:  # finished, not cancelled: the slots are still taken
            self.submit(1)
        self.assertEqual(still.exception.code, "quota_exceeded")
        self.svc.coord.cancel_plan(mid)
        self.assertEqual(self.job(mid, "run")["state"], "succeeded")  # cancelling a finished plan rewrites nothing
        later = self.submit(1)
        self.tick()
        self.assertIn(self.device_of(later), (small, large))
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) c FROM plans")["c"], 3)
        rows = self.svc.store.q("SELECT job_id FROM attempts")
        self.assertEqual(sorted(r["job_id"] for r in rows), sorted(f"{p}.run" for p in (big, mid, later)))

    def chain(self):
        def job(key, deps):
            return {"key": key, "op": lw.INFERENCE_OP, "deps": deps,
                    "args": {"model_id": "victor-local", "prompt": "hi", "estimated_bytes": 1 * GIB}}
        return self.plan([job("first", []), job("second", ["first"])], auto_approve=True)

    def test_dependent_job_waits_for_its_dependency_across_real_workers_then_runs(self):
        pid = self.chain()
        self.tick()
        self.assertEqual(self.job(pid, "second")["state"], "queued")
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=?", (f"{pid}.second",)))
        for _ in range(8):
            self.cycle("large")
            self.cycle("small")
            self.tick()
        self.assertEqual(self.job(pid, "first")["state"], "succeeded")
        self.assertEqual(self.job(pid, "second")["state"], "succeeded")
        rows = self.svc.store.q("SELECT job_id FROM attempts ORDER BY job_id")
        self.assertEqual([r["job_id"] for r in rows], [f"{pid}.first", f"{pid}.second"])  # one attempt each
        self.assertEqual(sum(w.model.calls for w in self.workers.values()), 2)

    def test_failed_dependency_ends_the_dependent_job_without_running_it_on_any_worker(self):
        pid = self.chain()
        self.tick()
        first_device = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.first",))["device_id"]
        holder = next(n for n, w in self.workers.items() if w.device == first_device)
        other = "small" if holder == "large" else "large"
        self.workers[holder].model.down = True  # the model dies after the first job was assigned
        for _ in range(8):
            self.cycle(holder)
            self.cycle(other)
            self.tick()
        self.assertEqual(self.job(pid, "first")["state"], "failed")
        second = self.job(pid, "second")
        self.assertEqual(second["state"], "dep_failed")
        self.assertIn("failed", second["note"])
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=?", (f"{pid}.second",)))
        self.assertEqual(self.workers[holder].model.calls, 1)  # only the first job's single try
        self.assertEqual(self.workers[other].model.calls, 0)   # the dependent job was never given to the other worker

    def test_cancelled_dependency_ends_the_dependent_job_without_running_it_on_any_worker(self):
        pid = self.chain()
        self.tick()
        first = f"{pid}.first"
        self.assertEqual(self.job(pid, "first")["state"], "assigned")
        self.assertEqual(self.svc.coord.cancel_job(first), "cancelling")  # held by a worker that has not started it
        for _ in range(8):
            self.cycle("large")
            self.cycle("small")
            self.tick()
        self.assertEqual(self.job(pid, "first")["state"], "cancelled")
        second = self.job(pid, "second")
        self.assertEqual(second["state"], "dep_failed")
        self.assertIn("cancelled", second["note"])
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=?", (f"{pid}.second",)))
        self.assertEqual(sum(w.model.calls for w in self.workers.values()), 0)  # neither job ever reached a model

    def test_cancelling_a_queued_job_before_dispatch_means_no_worker_ever_gets_or_runs_it(self):
        big = self.submit(12)  # fits neither worker (3 and 7 GiB budgets), so it stays queued
        fits = self.submit(1)
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "queued")
        self.assertEqual(self.svc.coord.cancel_job(f"{big}.run"), "cancelled")  # queued: ends at once, nothing to tell a worker
        self.assertEqual(self.svc.coord.cancel_job(f"{big}.run"), "cancelled")  # asking again changes nothing
        for _ in range(6):
            self.cycle("large")
            self.cycle("small")
            self.tick()
        self.assertEqual(self.job(big, "run")["state"], "cancelled")
        self.assertIsNone(self.device_of(big))  # never leased to any worker
        self.assertEqual(self.job(fits, "run")["state"], "succeeded")  # other work is untouched
        self.assertEqual(sum(w.model.calls for w in self.workers.values()), 1)  # only the other job reached a model

    def test_revoking_the_worker_that_holds_an_unstarted_job_requeues_it_for_the_other_worker_once(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        other = "small" if holder == "large" else "large"
        self.assertEqual(self.job(job, "run")["state"], "assigned")  # leased, but the worker has not run it
        self.svc.coord.revoke_device(first)
        self.assertEqual(self.job(job, "run")["state"], "queued")  # nothing ran, so it can safely go again
        with self.assertRaises(lw.WorkerError):
            self.cycle(holder)  # the revoked worker is refused and never runs it
        self.cycle(other)
        self.tick()
        for _ in range(6):
            self.cycle(other)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(json.loads(row["result_json"])["output"], "ok")
        rows = self.svc.store.q("SELECT device_id, n, state FROM attempts WHERE job_id=? ORDER BY n", (f"{job}.run",))
        self.assertEqual([(r["device_id"], r["n"], r["state"]) for r in rows],
                         [(first, 1, "lost"), (self.workers[other].device, 2, "done")])  # the number is never reused
        self.assertEqual(self.workers[holder].model.calls, 0)
        self.assertEqual(self.workers[other].model.calls, 1)

    def test_revoking_a_worker_in_the_middle_of_a_run_is_not_replayed_on_the_other_worker(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        other = "small" if holder == "large" else "large"
        model = self.workers[holder].model
        real_complete = model.complete

        def revoke_then_finish(prompt, max_tokens, seconds, cancelled):
            self.svc.coord.revoke_device(first)  # the owner revokes while the model is running
            return real_complete(prompt, max_tokens, seconds, cancelled)

        model.complete = revoke_then_finish
        try:
            for _ in range(4):
                try:
                    self.cycle(holder)
                except lw.WorkerError:
                    break
                self.tick()
        finally:
            model.complete = real_complete
        for _ in range(6):
            self.cycle(other)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "needs_review")  # outcome unknown: held for the owner, never auto-replayed
        self.assertIsNone(row["result_json"])  # the revoked worker's result is not accepted
        self.assertEqual(self.workers[other].model.calls, 0)  # and the job is not run again somewhere else
        rows = self.svc.store.q("SELECT device_id FROM attempts WHERE job_id=?", (f"{job}.run",))
        self.assertEqual([r["device_id"] for r in rows], [first])

    def test_revoking_the_worker_mid_run_of_a_dependency_ends_the_dependent_job_without_running_it(self):
        pid = self.chain()
        self.tick()
        first_id = f"{pid}.first"
        device = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (first_id,))["device_id"]
        holder = next(n for n, w in self.workers.items() if w.device == device)
        other = "small" if holder == "large" else "large"
        model = self.workers[holder].model
        real_complete = model.complete

        def revoke_then_finish(prompt, max_tokens, seconds, cancelled):
            self.svc.coord.revoke_device(device)  # the owner revokes while the dependency is running
            return real_complete(prompt, max_tokens, seconds, cancelled)

        model.complete = revoke_then_finish
        try:
            for _ in range(4):
                try:
                    self.cycle(holder)
                except lw.WorkerError:
                    break
                self.tick()
        finally:
            model.complete = real_complete
        for _ in range(6):
            self.cycle(other)
            self.tick()
        self.assertEqual(self.job(pid, "first")["state"], "needs_review")  # outcome unknown: held, not replayed
        second = self.job(pid, "second")
        self.assertEqual(second["state"], "dep_failed")
        self.assertIn("needs_review", second["note"])
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=?", (f"{pid}.second",)))
        self.assertEqual(self.workers[other].model.calls, 0)  # neither job was handed to the other worker
        self.assertEqual(model.calls, 1)  # the dependency ran once, on the revoked worker only

    def test_worker_silent_with_an_unstarted_lease_loses_it_to_the_other_worker_and_never_runs_it_on_return(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        other = "small" if holder == "large" else "large"
        self.assertEqual(self.job(job, "run")["state"], "assigned")  # leased; the worker has not exchanged since
        self.tick(advance=200)  # past lease_s (90) and offline_after_s (45): the holder is silent
        self.cycle(other)  # only the other worker keeps talking
        self.tick()
        for _ in range(6):
            self.cycle(other)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")  # nothing ran on the silent worker, so it moved safely
        self.assertEqual(json.loads(row["result_json"])["output"], "ok")
        for _ in range(3):  # the silent worker comes back: it must not run or report the job it lost
            self.cycle(holder)
            self.tick()
        self.assertEqual(self.workers[holder].model.calls, 0)
        self.assertEqual(self.workers[other].model.calls, 1)
        rows = self.svc.store.q("SELECT device_id, n, state FROM attempts WHERE job_id=? ORDER BY n", (f"{job}.run",))
        self.assertEqual([(r["device_id"], r["n"], r["state"]) for r in rows],
                         [(first, 1, "lost"), (self.workers[other].device, 2, "done")])
        self.assertEqual(self.job(job, "run")["state"], "succeeded")

    def test_a_result_sent_by_the_wrong_worker_is_refused_and_the_real_holder_still_finishes_the_job(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        other = "small" if holder == "large" else "large"
        liar = self.workers[other]
        self.assertEqual(self.job(job, "run")["state"], "assigned")
        with liar.j.db:  # the other (enrolled, trusted) worker sends a made-up result for a job it does not hold
            liar.j.queue(liar.device, "complete", {"job_id": f"{job}.run", "attempt": 1, "result": {"output": "forged"}})
        self.cycle(other)
        self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "assigned")  # nothing was accepted; the job is still the holder's
        self.assertIsNone(row["result_json"])
        self.assertEqual(self.device_of(job), first)
        self.assertTrue(self.svc.store.one("SELECT 1 FROM events WHERE kind='stale_result_rejected' AND job_id=? AND device_id=?",
                                           (f"{job}.run", liar.device)))
        for _ in range(6):
            self.cycle(holder)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(json.loads(row["result_json"])["output"], "ok")  # the holder's real result, not the forged one
        self.assertEqual(self.workers[holder].model.calls, 1)
        self.assertEqual(liar.model.calls, 0)
        rows = self.svc.store.q("SELECT device_id, n, state FROM attempts WHERE job_id=?", (f"{job}.run",))
        self.assertEqual([(r["device_id"], r["n"], r["state"]) for r in rows], [(first, 1, "done")])

    def test_a_late_duplicate_result_from_the_holder_after_the_job_finished_changes_nothing(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        w = self.workers[holder]
        for _ in range(6):
            self.cycle(holder)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")
        before = row["result_json"]
        with w.j.db:  # the holder (e.g. after a lost ACK) sends a different "complete" for the finished attempt again
            w.j.queue(w.device, "complete", {"job_id": f"{job}.run", "attempt": 1, "result": {"output": "late"}})
        for _ in range(3):
            self.cycle(holder)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(row["result_json"], before)  # the first stored result stands
        self.assertEqual(json.loads(row["result_json"])["output"], "ok")
        self.assertEqual(w.model.calls, 1)  # and nothing ran again
        self.assertTrue(self.svc.store.one("SELECT 1 FROM events WHERE kind='stale_result_rejected' AND job_id=? AND device_id=?",
                                           (f"{job}.run", w.device)))  # the late frame was seen and refused, not just ignored
        rows = self.svc.store.q("SELECT device_id, n, state FROM attempts WHERE job_id=?", (f"{job}.run",))
        self.assertEqual([(r["device_id"], r["n"], r["state"]) for r in rows], [(first, 1, "done")])

    def test_a_failure_sent_by_the_wrong_worker_is_refused_and_the_real_holder_still_finishes_the_job(self):
        job = self.submit(1)
        self.tick()
        first = self.device_of(job)
        holder = next(n for n, w in self.workers.items() if w.device == first)
        other = "small" if holder == "large" else "large"
        liar = self.workers[other]
        with liar.j.db:  # the other (enrolled, trusted) worker reports a made-up failure for a job it does not hold
            liar.j.queue(liar.device, "fail", {"job_id": f"{job}.run", "attempt": 1,
                                               "error": {"code": "internal", "message": "forged failure"},
                                               "side_effects": "none"})
        self.cycle(other)
        self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "assigned")  # the forged failure was not accepted; the job is still the holder's
        self.assertEqual(self.device_of(job), first)
        self.assertTrue(self.svc.store.one("SELECT 1 FROM events WHERE kind='stale_result_rejected' AND job_id=? AND device_id=?",
                                           (f"{job}.run", liar.device)))
        for _ in range(6):
            self.cycle(holder)
            self.tick()
        row = self.job(job, "run")
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(self.workers[holder].model.calls, 1)
        self.assertEqual(liar.model.calls, 0)
        rows = self.svc.store.q("SELECT device_id, n, state FROM attempts WHERE job_id=?", (f"{job}.run",))
        self.assertEqual([(r["device_id"], r["n"], r["state"]) for r in rows], [(first, 1, "done")])


if __name__ == "__main__":
    unittest.main()
