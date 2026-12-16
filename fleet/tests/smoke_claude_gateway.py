"""Exercise real Claude Code through a scripted local API; no real model."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import threading

from claude_fixture import call_claude
from smoke_codex_gateway import FLEET, FleetService, ThreadedHTTPS, WorkerHandler, tls_per_connection, server_context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("claude", type=Path)
    args = parser.parse_args()
    binary = args.claude.resolve(strict=True)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error("Claude path is not an executable file")
    import mcp

    with tempfile.TemporaryDirectory(prefix="victor-claude-smoke-") as temp:
        work = Path(temp)
        service = FleetService(work / "fleet", {"port": 0})
        try:
            handler = type("SyntheticHandler", (WorkerHandler,), {"service": service})
            with ThreadedHTTPS(("127.0.0.1", 0), handler) as listener:
                tls_per_connection(listener, server_context(service.crt, service.key))
                thread = threading.Thread(target=listener.serve_forever, daemon=True)
                thread.start()
                try:
                    token = service.clients.create({
                        "name": "claude-offline-fixture", "project": "fixture", "operations": ["hash_files"],
                    })["credential"]
                    credential = work / "proposal.credential"
                    with os.fdopen(os.open(credential, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                        stream.write(token + "\n")
                    env = {
                        "PYTHONPATH": os.pathsep.join((str(FLEET), str(Path(mcp.__file__).resolve().parents[1]))),
                        "VICTOR_AGENT_URL": f"https://127.0.0.1:{listener.server_port}",
                        "VICTOR_AGENT_CERT_SHA256": service.fingerprint,
                        "VICTOR_AGENT_PROJECT": "fixture",
                        "VICTOR_AGENT_CREDENTIAL_FILE": str(credential),
                    }
                    ask = {"request_id": "claude-local-smoke", "spec": {
                        "title": "Synthetic Claude proposal", "jobs": [{"key": "hash", "op": "hash_files"}],
                    }}
                    result = call_claude(binary, work / "first", env, sys.executable, "submit_proposal", ask)
                    repeat = call_claude(binary, work / "second", env, sys.executable, "submit_proposal", ask)
                    if result.get("is_error") or repeat.get("is_error"):
                        raise RuntimeError("The actual Claude tool call failed")
                    rows = service.store.q("SELECT state,attempts FROM jobs")
                    if [(row["state"], row["attempts"]) for row in rows] != [("queued", 0)]:
                        raise RuntimeError("Expected exactly one unassigned synthetic job after retry")
                    plans = service.store.q("SELECT state FROM plans")
                    if [row["state"] for row in plans] != ["proposed"]:
                        raise RuntimeError("Expected exactly one unapproved plan after retry")
                finally:
                    listener.shutdown()
                    thread.join(timeout=5)
        finally:
            service.store.close()
    print("Claude Code invoked submit twice; one proposed plan, zero attempts. Scripted API, no model or account.")


if __name__ == "__main__":
    main()
