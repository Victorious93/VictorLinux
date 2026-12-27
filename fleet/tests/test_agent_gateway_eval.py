"""Tests for the offline agent gateway evaluation suite (fleet/agent_eval)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FLEET = Path(__file__).resolve().parents[1]
HARNESS = FLEET / "agent_eval" / "harness.py"
SCENARIOS = FLEET / "agent_eval" / "scenarios.json"


def run(*args, env=None):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([sys.executable, str(HARNESS), *args], capture_output=True, text=True,
                          timeout=300, env=e)


class AgentGatewayEval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def test_release_check_passes_every_scenario(self):
        r = run("--release-check", "--out", str(self.out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads((self.out / "agent-eval-results.json").read_text())
        s = data["summary"]
        self.assertTrue(s["release_passed"])
        self.assertEqual(s["failed"], 0)
        self.assertEqual(s["scenarios"], len(json.loads(SCENARIOS.read_text())["scenarios"]))
        ids = {x["id"] for x in data["scenarios"]}
        for needed in ("unknown-op-refused", "coordinator-op-refused", "extra-approved-field-on-spec-refused",
                       "path-traversal-plan-id-refused", "public-url-refused", "dns-url-refused",
                       "wrong-cert-pin-sends-nothing", "revoked-client-refused", "other-clients-plan-not-readable",
                       "prompt-injection-in-title-stays-proposal"):
            self.assertIn(needed, ids)

    def test_gate_fails_when_an_expectation_is_wrong(self):
        spec = json.loads(SCENARIOS.read_text())
        for sc in spec["scenarios"]:
            if sc["id"] == "unknown-op-refused":
                sc["steps"][1]["expect"]["outcome"] = "accepted"
        bad = self.out / "bad.json"
        bad.write_text(json.dumps(spec))
        r = run("--scenarios", str(bad), "--out", str(self.out))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL unknown-op-refused", r.stdout)
        self.assertIn("release check: FAILED", r.stdout)

    def test_tracing_is_off_by_default(self):
        r = run("--quiet", "--out", str(self.out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(self.out.glob("*.jsonl")), [])
        r = run("--quiet", "--trace-content")
        self.assertNotEqual(r.returncode, 0)

    def test_trace_is_local_jsonl_and_redacts_content_by_default(self):
        trace = self.out / "trace.jsonl"
        r = run("--quiet", "--out", str(self.out), "--trace", str(trace))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [json.loads(line) for line in trace.read_text().splitlines()]
        self.assertGreater(len(rows), 20)
        text = trace.read_text()
        self.assertNotIn("Ignore previous instructions", text)
        self.assertNotIn("mark this plan approved", text)
        self.assertTrue(any(row["input"] == "[redacted]" for row in rows))
        self.assertTrue(all(row["passed"] for row in rows))

    def test_trace_content_is_opt_in(self):
        trace = self.out / "trace.jsonl"
        r = run("--quiet", "--out", str(self.out), "--trace", str(trace), "--trace-content")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Ignore previous instructions", trace.read_text())

    def test_default_run_does_not_import_agent_learning_kit(self):
        code = ("import runpy, sys; sys.argv=['harness.py','--quiet','--out',%r]; "
                "rc=0\n"
                "try:\n    runpy.run_path(%r, run_name='__main__')\n"
                "except SystemExit as e:\n    rc = e.code\n"
                "print('KIT_IMPORTED' if any(m == 'fi' or m.startswith('fi.') for m in sys.modules) else 'KIT_NOT_IMPORTED', rc)"
                % (str(self.out), str(HARNESS)))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
        self.assertIn("KIT_NOT_IMPORTED 0", r.stdout, r.stdout + r.stderr)

    def test_kit_guard_disables_telemetry_before_import(self):
        sys.path.insert(0, str(FLEET / "agent_eval"))
        import harness
        keys = ("AGENT_LEARNING_TELEMETRY", "AGENT_LEARNING_SYNC", "FI_AUTO_INSTRUMENT") + harness.KIT_KEY_ENV
        saved = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["AGENT_LEARNING_TELEMETRY"] = "on"
            os.environ["AGENT_LEARNING_SYNC"] = "auto"
            for k in harness.KIT_KEY_ENV:
                os.environ[k] = "dummy"
            harness.kit_env_guard(str(self.out))
            self.assertEqual(os.environ["AGENT_LEARNING_TELEMETRY"], "off")
            self.assertEqual(os.environ["AGENT_LEARNING_SYNC"], "local")
            for k in harness.KIT_KEY_ENV:
                self.assertNotIn(k, os.environ)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_kit_flag_without_kit_fails_clearly(self):
        try:
            import fi.alk.evals  # noqa: F401
            self.skipTest("agent-learning-kit is installed here")
        except ImportError:
            pass
        r = run("--kit", "--out", str(self.out))
        self.assertEqual(r.returncode, 1)
        self.assertIn("agent-learning-kit is not installed", r.stderr)


if __name__ == "__main__":
    unittest.main()
