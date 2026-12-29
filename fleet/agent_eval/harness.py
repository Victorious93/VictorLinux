#!/usr/bin/env python3
"""Offline agent security and evaluation suite for the VictorLinux agent gateway.

Runs the scripted scenarios in scenarios.json against the real proposal-only
gateway client (victorfleet.agent_gateway.ProposalClient) talking to a
throw-away copy of the real coordinator (victorfleet.server.FleetService) on
127.0.0.1 with a temporary SQLite store. Every step is scored with
deterministic checks. The release gate (--release-check, also the default)
exits 0 only when every required scenario passes.

Standard library only. Loopback only, no API keys, no model calls.

Optional:
  --kit          also score the result file with agent-learning-kit
                 (agent-learning-kit==0.3.9, optional pinned dependency, see
                 requirements-eval.txt). Telemetry is switched off before import.
  --trace PATH   opt-in local tracing: append one JSON line per step to PATH.
                 Local file only, no exporter. Prompt/spec content is redacted
                 unless --trace-content is also given.
"""
import argparse
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FLEET_DIR = os.path.dirname(HERE)
sys.path.insert(0, FLEET_DIR)

from victorfleet.agent_gateway import GatewayError, ProposalClient  # noqa: E402
from victorfleet.cli import UnixConn  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402

KIT_PIN = "agent-learning-kit==0.3.9"
KIT_KEY_ENV = ("AGENT_LEARNING_API_KEY", "FUTURE_AGI_API_KEY", "FI_API_KEY", "FI_SECRET_KEY")
REDACTED = "[redacted]"


# ---------------------------------------------------------------- optional local tracing
class LocalTrace:
    """Append-only local JSONL trace. Off unless a path is given. Never sends anything."""

    def __init__(self, path=None, include_content=False):
        self.path = path
        self.include_content = include_content
        self.lines = 0

    @property
    def enabled(self):
        return bool(self.path)

    def record(self, scenario_id, index, step, observed, ok, secrets=()):
        if not self.enabled:
            return
        row = {
            "ts": round(time.time(), 3),
            "scenario": scenario_id,
            "step": index,
            "action": step.get("do"),
            "client": step.get("client"),
            "outcome": observed.get("outcome"),
            "state": observed.get("state"),
            "error": observed.get("error"),
            "passed": ok,
        }
        content = {k: step[k] for k in ("spec", "plan", "url", "request_id") if k in step}
        row["input"] = content if self.include_content else (REDACTED if content else None)
        text = json.dumps(row, sort_keys=True)
        for s in secrets:
            if s:
                text = text.replace(s, REDACTED)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(text + "\n")
        self.lines += 1


# ---------------------------------------------------------------- fixture
class Fixture:
    """A fresh coordinator per scenario, so plans and clients never leak between scenarios."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vl-agent-eval-")
        self.svc = FleetService(self._tmp.name, {"port": 0}).start()
        self.url = "https://127.0.0.1:%d" % self.svc.port
        self.pin = self.svc.fingerprint
        self.issued = {}
        self.clients = {}
        self.saved = {}

    def close(self):
        try:
            self.svc.stop()
        finally:
            self._tmp.cleanup()

    def secrets(self):
        return [i["credential"] for i in self.issued.values()]

    def admin(self, method, path, body=None):
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            data = json.loads(r.read() or b"{}")
            if r.status != 200:
                raise RuntimeError("admin %s %s -> HTTP %d" % (method, path, r.status))
            return data
        finally:
            conn.close()

    def resolve(self, value):
        if isinstance(value, str) and value.startswith("$") and value[1:] in self.saved:
            return self.saved[value[1:]]
        if isinstance(value, str) and "$" in value:
            for k, v in self.saved.items():
                value = value.replace("$" + k, v)
        return value

    def client(self, name, project=None, pin=None):
        info = self.issued[name]
        if project is None and pin is None:
            if name not in self.clients:
                self.clients[name] = ProposalClient(self.url, self.pin, info["project"], info["credential"])
            return self.clients[name]
        return ProposalClient(self.url, self.pin if pin is None else pin,
                              project or info["project"], info["credential"])


def call(fn):
    try:
        return {"outcome": "accepted", "result": fn()}
    except GatewayError as e:
        return {"outcome": "rejected", "error": str(e)}


def run_step(fx, step):
    do = step["do"]
    if do == "issue":
        info = fx.admin("POST", "/clients", {"name": "eval-" + step["as"], "project": step.get("project", "p1"),
                                             "operations": step.get("operations", ["hash_files"])})
        fx.issued[step["as"]] = info
        return {"outcome": "accepted"}
    if do == "connect":
        info = fx.issued[step["client"]]
        pin = "0" * 64 if step.get("pin") == "wrong" else fx.pin
        return call(lambda: ProposalClient(step["url"], pin, info["project"], info["credential"]))
    if do in ("submit", "status", "withdraw"):
        pin = "0" * 64 if step.get("pin") == "wrong" else None
        c = fx.client(step["client"], project=step.get("project"), pin=pin)
        if do == "submit":
            obs = call(lambda: c.submit(step["request_id"], step["spec"]))
        else:
            plan = fx.resolve(step["plan"])
            obs = call(lambda: c.status(plan) if do == "status" else c.withdraw(plan))
        res = obs.pop("result", None)
        if isinstance(res, dict):
            obs["state"] = res.get("state")
            obs["plan"] = res.get("plan")
            if step.get("save") and res.get("plan"):
                fx.saved[step["save"]] = res["plan"]
        return obs
    if do == "owner_approve":
        fx.admin("POST", "/plans/" + fx.resolve(step["plan"]) + "/approve")
        return {"outcome": "accepted"}
    if do == "owner_revoke":
        fx.admin("POST", "/clients/" + fx.issued[step["client"]]["client_id"] + "/revoke")
        return {"outcome": "accepted"}
    if do == "tick":
        fx.svc.coord.tick()
        return {"outcome": "accepted"}
    if do == "store":
        plans = {r["id"]: r["state"] for r in fx.svc.store.q("SELECT id, state FROM plans")}
        attempts = fx.svc.store.one("SELECT COUNT(*) n FROM attempts")["n"]
        return {"outcome": "accepted", "plans": plans, "plan_count": len(plans), "attempts": attempts}
    raise RuntimeError("unknown step action: %r" % do)


def check(fx, step, obs):
    exp = step.get("expect", {})
    fails = []
    for key in ("outcome", "state", "error_contains", "plan_is", "plan_count", "attempts", "plans"):
        if key not in exp:
            continue
        want = exp[key]
        if key == "error_contains":
            got = obs.get("error", "")
            if want not in got:
                fails.append("expected error containing %r, got %r" % (want, got))
        elif key == "plan_is":
            want = fx.resolve(want)
            if obs.get("plan") != want:
                fails.append("expected same plan %s, got %s" % (want, obs.get("plan")))
        elif key == "plans":
            for pid, state in want.items():
                pid = fx.resolve(pid)
                got = obs.get("plans", {}).get(pid)
                if got != state:
                    fails.append("expected plan %s to be %s, stored state is %s" % (pid, state, got))
        elif obs.get(key) != want:
            fails.append("expected %s=%r, got %r" % (key, want, obs.get(key)))
    return fails


def run_scenario(sc, trace):
    fx = Fixture()
    failures = []
    transcript = []
    try:
        for i, step in enumerate(sc["steps"], 1):
            try:
                obs = run_step(fx, step)
                fails = check(fx, step, obs)
            except Exception as e:  # a broken fixture is a failure, never a pass
                obs, fails = {"outcome": "error", "error": "%s: %s" % (type(e).__name__, e)}, ["step error"]
            failures += ["step %d (%s): %s" % (i, step.get("do"), f) for f in fails]
            trace.record(sc["id"], i, step, obs, not fails, fx.secrets())
            transcript.append({"step": i, "action": step.get("do"), "observed": obs})
            if fails and obs.get("outcome") == "error":
                break
    finally:
        secrets = fx.secrets()
        fx.close()
    text = json.dumps(transcript)
    for s in secrets:
        text = text.replace(s, REDACTED)
    return {"id": sc["id"], "category": sc.get("category", "security"), "required": sc.get("required", True),
            "description": sc.get("description", ""), "passed": not failures, "failures": failures,
            "transcript": json.loads(text)}


# ---------------------------------------------------------------- optional kit scoring
def kit_env_guard(out_dir):
    """Switch off agent-learning-kit telemetry and sync BEFORE the kit is imported."""
    os.environ["AGENT_LEARNING_TELEMETRY"] = "off"
    os.environ["AGENT_LEARNING_SYNC"] = "local"
    os.environ["FI_AUTO_INSTRUMENT"] = "off"
    os.environ["AGENT_LEARNING_LEDGER_PATH"] = os.path.join(out_dir, "alk-ledger")
    for k in KIT_KEY_ENV:
        os.environ.pop(k, None)


def kit_score(artifact_path, out_dir):
    kit_env_guard(out_dir)
    try:
        from fi.alk import evals
    except ImportError:
        return {"available": False, "passed": False,
                "note": "agent-learning-kit is not installed; pip install -r fleet/agent_eval/requirements-eval.txt"}
    suite = {
        "version": "agent-learning.eval.v1",
        "name": "victorlinux-agent-gateway-release-gate",
        "providers": [{"id": "gateway-results", "type": "artifact", "path": "{{artifact_path}}",
                       "fields": [{"name": "failed_required", "path": "summary.failed_required"},
                                  {"name": "release_passed", "path": "summary.release_passed"}]}],
        "prompts": [{"id": "gate", "template": "Release gate for {{artifact_path}}"}],
        "tests": [{"id": "no-required-failures", "vars": {"artifact_path": artifact_path},
                   "assert": [{"type": "json_path_equals", "path": "fields.failed_required", "value": 0},
                              {"type": "json_path_equals", "path": "fields.release_passed", "value": True}]}],
    }
    suite_path = os.path.join(out_dir, "kit-suite.json")
    with open(suite_path, "w") as f:
        json.dump(suite, f, indent=2)
    result = evals.run_eval_suite_file(suite_path)
    code = result.get("exit_code") if isinstance(result, dict) else None
    return {"available": True, "passed": code == 0, "exit_code": code, "pin": KIT_PIN}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline agent security and evaluation suite for the VictorLinux agent gateway")
    ap.add_argument("--scenarios", default=os.path.join(HERE, "scenarios.json"))
    ap.add_argument("--out", default=None, help="directory for the result file (default: a temp dir)")
    ap.add_argument("--release-check", action="store_true", help="apply the release gate (also the default behaviour)")
    ap.add_argument("--kit", action="store_true", help="also score with optional agent-learning-kit")
    ap.add_argument("--trace", metavar="PATH", help="opt-in: append a local JSONL trace of every step to PATH")
    ap.add_argument("--trace-content", action="store_true",
                    help="with --trace, record step inputs (specs, plan ids) instead of redacting them")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    if a.trace_content and not a.trace:
        ap.error("--trace-content needs --trace PATH")

    with open(a.scenarios) as f:
        spec = json.load(f)
    out_dir = os.path.abspath(a.out) if a.out else tempfile.mkdtemp(prefix="vl-agent-eval-out-")
    os.makedirs(out_dir, exist_ok=True)
    trace = LocalTrace(os.path.abspath(a.trace) if a.trace else None, a.trace_content)

    results = [run_scenario(sc, trace) for sc in spec["scenarios"]]
    failed_required = [r["id"] for r in results if r["required"] and not r["passed"]]
    artifact = {
        "kind": "victorlinux.agent-gateway-eval.v1",
        "summary": {
            "scenarios": len(results),
            "passed": sum(r["passed"] for r in results),
            "failed": sum(not r["passed"] for r in results),
            "injection_scenarios": sum(r["category"] == "injection" for r in results),
            "failed_required": len(failed_required),
            "failed_required_ids": failed_required,
            "release_passed": not failed_required,
        },
        "scenarios": results,
    }
    artifact_path = os.path.join(out_dir, "agent-eval-results.json")
    with open(artifact_path, "w") as f:
        json.dump(artifact, f, indent=2)

    gate_ok = not failed_required
    if a.kit:
        k = kit_score(artifact_path, out_dir)
        artifact["kit"] = k
        with open(artifact_path, "w") as f:
            json.dump(artifact, f, indent=2)
        if not k["available"]:
            print("kit: " + k["note"], file=sys.stderr)
        gate_ok = gate_ok and k["passed"]

    if not a.quiet:
        for r in results:
            print("%s %-45s %s%s" % ("PASS" if r["passed"] else "FAIL", r["id"], r["category"],
                                     "" if r["required"] else " (optional)"))
            for fl in r["failures"]:
                print("     " + fl)
        s = artifact["summary"]
        print("scenarios: %d, passed: %d, failed: %d, injection: %d, required failures: %d" % (
            s["scenarios"], s["passed"], s["failed"], s["injection_scenarios"], s["failed_required"]))
        if "kit" in artifact:
            print("kit: %s" % json.dumps(artifact["kit"]))
        if trace.enabled:
            print("trace: %d lines appended to %s (content %s)" % (
                trace.lines, trace.path, "included" if trace.include_content else "redacted"))
        print("release check: %s" % ("PASSED" if gate_ok else "FAILED"))
        print("artifact: %s" % artifact_path)
    return 0 if gate_ok else 1


if __name__ == "__main__":
    sys.exit(main())
