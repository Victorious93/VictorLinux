"""One loopback-only coordinator, two real hosts, one synthetic checksum."""
import argparse
from pathlib import Path
import hashlib
import json
import os
import socket
import queue
import sys
import tempfile
import threading

from claude_fixture import call_claude
from smoke_codex_gateway import (
    FLEET, FleetService, ThreadedHTTPS, WorkerHandler, check_catalog,
    tls_per_connection, server_context,
)
from victorfleet.protocol import envelope


def issue(service, work, listener, name, sdk):
    client = service.clients.create({
        "name": name, "project": "fixture", "operations": ["hash_files"],
    })
    path = work / (name + ".credential")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(client["credential"] + "\n")
    return client["client_id"], {
        "PYTHONPATH": os.pathsep.join((str(FLEET), str(sdk))),
        "VICTOR_AGENT_URL": f"https://127.0.0.1:{listener.server_port}",
        "VICTOR_AGENT_CERT_SHA256": service.fingerprint,
        "VICTOR_AGENT_PROJECT": "fixture",
        "VICTOR_AGENT_CREDENTIAL_FILE": str(path),
    }


def exercise(service, call, plan, claude, work, env, owner_a, rejections):
    coord = service.coord
    store = service.store
    worker = {"id": "fixture-worker"}
    with store.tx() as db:
        db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) VALUES(?,?,?,?,?,?)",
                   (worker["id"], "Fixture", "fixture-key", "fixture-pin", "fixture-token", coord.now()))

    def receive(kind, payload):
        return coord.handle(worker, envelope(kind, worker["id"], "coordinator", payload))

    receive("hello", {"capabilities": {
        "operations": {"hash_files": {"available": True, "granted": True}},
        "root": {"available": False, "granted": False},
        "device_state": {"battery_percent": 80, "charging": True, "thermal": "none",
                         "free_storage_bytes": 1 << 30},
        "max_concurrent": 1,
    }, "app_version": "fixture-1", "running": []})
    coord.tick()
    if coord.drain(worker["id"]):
        raise RuntimeError("The synthetic worker received work before simulated owner approval")

    foreign = call_claude(claude, work / "claude-foreign", env, sys.executable,
                          "get_proposal_status", {"plan_id": plan})
    try:
        rejected = rejections.get_nowait()
    except queue.Empty as exc:
        raise RuntimeError("Claude did not reach the coordinator's status rejection") from exc
    if rejected != (f"/v1/client/plans/{plan}", "unknown_job"):
        raise RuntimeError(f"The coordinator rejected the wrong request type: {rejected[1]}")
    content = json.dumps(foreign.get("content"))
    if (foreign.get("is_error") is not True and "<tool_use_error>" not in content
            and "Coordinator rejected request: HTTP 404" not in content):
        raise RuntimeError("Claude did not receive a tool error for denied cross-client status")

    coord.approve_plan(plan)
    coord.tick()
    messages = coord.drain(worker["id"])
    assignments = [m["payload"] for m in messages if m["type"] == "assignment"]
    if len(assignments) != 1:
        raise RuntimeError("Expected exactly one synthetic assignment after simulated owner approval")
    ids = {k: assignments[0][k] for k in ("job_id", "attempt")}
    if ids != {"job_id": plan + ".hash", "attempt": 1}:
        raise RuntimeError("The assignment was not the approved plan's first attempt")
    coord.ack_outbox(worker["id"], [m["msg_id"] for m in messages])
    receive("ack", ids)
    digest = hashlib.sha256(b"victor-harness-fixture\n").hexdigest()
    receive("complete", dict(ids, result={"sha256": digest}))
    status = call(7, "get_proposal_status", {"plan_id": plan})
    if status.get("jobs") != [{"id": ids["job_id"], "op": "hash_files", "state": "succeeded", "attempts": 1}]:
        raise RuntimeError("Codex did not see the synthetic completion")
    row = store.one("SELECT result_json FROM jobs WHERE id=?", (ids["job_id"],))
    if json.loads(row["result_json"]) != {"sha256": digest} or digest in json.dumps(status):
        raise RuntimeError("Expected the checksum only in owner-side coordinator state")
    service.clients.revoke(owner_a)
    call(8, "get_proposal_status", {"plan_id": plan}, error_http=401)
    try:
        revoked = rejections.get_nowait()
    except queue.Empty as exc:
        raise RuntimeError("The revoked Codex client did not reach the coordinator") from exc
    if revoked != (f"/v1/client/plans/{plan}", "unauthorized"):
        raise RuntimeError(f"The revoked request was not rejected as unauthorized: {revoked[1]}")
    proposal = {"request_id": "claude-shared-smoke", "spec": {
        "title": "Synthetic second-host proposal", "jobs": [{"key": "hash", "op": "hash_files"}],
    }}
    result = call_claude(claude, work / "claude-propose", env, sys.executable, "submit_proposal", proposal)
    repeat = call_claude(claude, work / "claude-retry", env, sys.executable, "submit_proposal", proposal)
    if result.get("is_error") or repeat.get("is_error"):
        raise RuntimeError("Claude could not submit and retry after the other client was revoked")
    jobs = sorted((r["state"], r["attempts"]) for r in store.q("SELECT state,attempts FROM jobs"))
    if jobs != [("queued", 0), ("succeeded", 1)]:
        raise RuntimeError("Expected one finished and one unapproved job after both retries")
    coord.tick()
    if any(m["type"] == "assignment" for m in coord.drain(worker["id"])):
        raise RuntimeError("The second client obtained an unapproved assignment")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex", type=Path)
    parser.add_argument("claude", type=Path)
    args = parser.parse_args()
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        parser.error("This smoke requires a disposable loopback-only network namespace")
    codex, claude = (p.resolve(strict=True) for p in (args.codex, args.claude))
    if not all(p.is_file() and os.access(p, os.X_OK) for p in (codex, claude)):
        parser.error("Both host paths must be executable files")
    import mcp

    with tempfile.TemporaryDirectory(prefix="victor-two-host-") as temp:
        work = Path(temp)
        service = FleetService(work / "fleet", {"port": 0, "plan_approval": True})
        try:
            rejections = queue.SimpleQueue()

            class SyntheticHandler(WorkerHandler):
                def _err(self, error):
                    rejections.put((self.path, error.code))
                    super()._err(error)

            SyntheticHandler.service = service
            handler = SyntheticHandler
            with ThreadedHTTPS(("127.0.0.1", 0), handler) as listener:
                tls_per_connection(listener, server_context(service.crt, service.key))
                thread = threading.Thread(target=listener.serve_forever, daemon=True)
                thread.start()
                try:
                    sdk = Path(mcp.__file__).resolve().parents[1]
                    owner_a, env_a = issue(service, work, listener, "codex-shared-fixture", sdk)
                    _, env_b = issue(service, work, listener, "claude-shared-fixture", sdk)
                    codex_work = work / "codex"
                    codex_work.mkdir(mode=0o700)
                    config = (
                        "[analytics]\nenabled = false\n[features]\napps = false\n"
                        f"[mcp_servers.victor-fleet]\ncommand = {json.dumps(sys.executable)}\n"
                        'args = ["-m", "victorfleet.agent_gateway"]\nstartup_timeout_sec = 10\n'
                        "[mcp_servers.victor-fleet.env]\n"
                    )
                    check_catalog(codex, codex_work, config, env_a, invoke=True,
                                  acceptance=lambda call, plan: exercise(
                                      service, call, plan, claude, work, env_b, owner_a, rejections))
                finally:
                    listener.shutdown()
                    thread.join(timeout=5)
        finally:
            service.store.close()
    print("Both hosts used one fixture coordinator; one simulated approval, one synthetic checksum, isolation and revocation passed.")


if __name__ == "__main__":
    main()
