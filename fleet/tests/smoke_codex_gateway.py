"""Opt-in Codex app-server tool discovery against a synthetic local gateway.

Pass an installed Codex executable. This uses fresh temporary configuration,
lists the tool catalog and optionally invokes proposal tools against the
disposable coordinator. No model turn, account or real worker is used.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading

FLEET = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLEET))
from victorfleet.server import FleetService, ThreadedHTTPS, WorkerHandler, tls_per_connection
from victorfleet.tlsutil import server_context

TOOLS = {"submit_proposal", "get_proposal_status", "withdraw_proposal"}


def check_catalog(codex, work, config, child_env, *, invoke=False, acceptance=None):
    home = work / "codex-home"
    home.mkdir()
    # Neither discover nor inherit the user's real Codex config, auth, or API keys.
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(work),
        "CODEX_HOME": str(home),
        "XDG_CONFIG_HOME": str(work / "xdg"),
        "XDG_CACHE_HOME": str(work / "cache"),
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "ALL_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    env_toml = "".join(f"{key} = {json.dumps(value)}\n" for key, value in child_env.items())
    (home / "config.toml").write_text(config + env_toml, encoding="utf-8")
    # Do not print raw server or host startup output: it is not the smoke verdict.
    with subprocess.Popen([str(codex), "app-server", "--stdio"], cwd=work, env=environment,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, start_new_session=True) as proc:
        responses = queue.Queue()

        def read_responses():
            for line in proc.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict) and type(value.get("id")) is int:
                    responses.put(value)
            responses.put(None)

        threading.Thread(target=read_responses, daemon=True).start()

        def send(message):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        def request(number, method, params):
            send({"id": number, "method": method, "params": params})
            try:
                reply = responses.get(timeout=20)
            except queue.Empty:
                raise RuntimeError(f"Codex timed out during {method}") from None
            if reply is None or reply.get("id") != number or "result" not in reply:
                raise RuntimeError(f"Codex did not complete {method}")
            return reply["result"]

        try:
            request(1, "initialize", {
                "clientInfo": {"name": "victorlinux-local-smoke", "version": "1"},
                "capabilities": {"experimentalApi": True, "explicitGatewayOauth": True},
            })
            send({"method": "initialized"})
            data = request(2, "mcpServerStatus/list", {"serverName": "victor-fleet", "limit": 1})["data"]
            if len(data) != 1 or data[0].get("name") != "victor-fleet":
                raise RuntimeError("Codex did not discover the configured local gateway")
            found = data[0]
            if (found.get("toolsError") or set(found.get("tools", {})) != TOOLS
                    or found.get("resources") or found.get("resourceTemplates")):
                raise RuntimeError("Unexpected or unavailable tool catalog")
            if invoke:
                check_proposal_calls(request, work, acceptance=acceptance)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)


def check_proposal_calls(request, work, *, acceptance=None):
    thread = request(3, "thread/start", {
        "cwd": str(work), "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only",
    })["thread"]["id"]

    def call(number, tool, arguments, *, error_http=None):
        result = request(number, "mcpServer/tool/call", {
            "threadId": thread, "server": "victor-fleet", "tool": tool, "arguments": arguments,
        })
        if error_http is not None:
            content = json.dumps(result.get("content")).lower()
            if (isinstance(result.get("structuredContent"), dict) or not (
                    result.get("isError") is True or result.get("is_error") is True
                    or "error" in content or f"http {error_http}" in content)):
                raise RuntimeError(f"Codex returned neither denial nor a tool error for HTTP {error_http}")
            return None
        if result.get("isError"):
            raise RuntimeError(f"Codex tool returned an error: {tool}")
        data = result.get("structuredContent")
        if not isinstance(data, dict):
            raise RuntimeError(f"Codex tool did not return structured data: {tool}")
        return data

    arguments = {"request_id": "codex-local-smoke-1", "spec": {
        "title": "Synthetic host proposal", "jobs": [{"key": "hash", "op": "hash_files"}],
    }}
    proposed = call(4, "submit_proposal", arguments)
    retried = call(5, "submit_proposal", arguments)
    plan = proposed.get("plan")
    if (not isinstance(plan, str) or not plan or proposed.get("state") != "proposed"
            or retried.get("plan") != plan or retried.get("state") != "proposed"):
        raise RuntimeError("Codex proposal retry did not preserve one unapproved plan")
    status = call(6, "get_proposal_status", {"plan_id": plan})
    jobs = status.get("jobs")
    if (status.get("plan") != plan or status.get("state") != "proposed" or not isinstance(jobs, list)
            or len(jobs) != 1 or jobs[0].get("attempts") != 0):
        raise RuntimeError("Codex status did not show a single unassigned job")
    if acceptance is not None:
        acceptance(call, plan)
        return
    withdrawn = call(7, "withdraw_proposal", {"plan_id": plan})
    if withdrawn.get("plan") != plan or withdrawn.get("state") != "cancelled":
        raise RuntimeError("Codex could not withdraw its unapproved proposal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex", type=Path, help="path to an already installed Codex executable")
    parser.add_argument("--invoke", action="store_true", help="invoke proposal tools on the disposable host")
    args = parser.parse_args()
    codex = args.codex.resolve(strict=True)
    if not codex.is_file() or not os.access(codex, os.X_OK):
        parser.error("Codex path is not an executable file")

    import mcp  # optional SDK, also available to the separate gateway process

    with tempfile.TemporaryDirectory(prefix="victor-codex-smoke-") as temp:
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
                        "name": "codex-discovery-fixture", "project": "fixture", "operations": ["hash_files"],
                    })["credential"]
                    credential = work / "proposal.credential"
                    with os.fdopen(os.open(credential, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                        stream.write(token + "\n")
                    child_env = {
                        "PYTHONPATH": os.pathsep.join((str(FLEET), str(Path(mcp.__file__).resolve().parents[1]))),
                        "VICTOR_AGENT_URL": f"https://127.0.0.1:{listener.server_port}",
                        "VICTOR_AGENT_CERT_SHA256": service.fingerprint,
                        "VICTOR_AGENT_PROJECT": "fixture",
                        "VICTOR_AGENT_CREDENTIAL_FILE": str(credential),
                    }
                    config = (
                        "[analytics]\nenabled = false\n[features]\napps = false\n"
                        f"[mcp_servers.victor-fleet]\ncommand = {json.dumps(sys.executable)}\n"
                        'args = ["-m", "victorfleet.agent_gateway"]\nstartup_timeout_sec = 10\n'
                        "[mcp_servers.victor-fleet.env]\n"
                    )
                    check_catalog(codex, work, config, child_env, invoke=args.invoke)
                    rows = service.store.q("SELECT state,attempts FROM jobs")
                    if args.invoke:
                        if [(row["state"], row["attempts"]) for row in rows] != [("cancelled", 0)]:
                            raise RuntimeError("Expected one withdrawn job without assignments")
                    elif rows:
                        raise RuntimeError("Discovery must not create any jobs")
                finally:
                    listener.shutdown()
                    thread.join(timeout=5)
        finally:
            service.store.close()
    print("Codex discovered exactly: " + ", ".join(sorted(TOOLS)))
    if args.invoke:
        print("Codex invoked submit, status and withdrawal; retry reused the plan. No assignment or model turn.")
    else:
        print("No model turn or tool call; no jobs created.")


if __name__ == "__main__":
    main()
