"""Test driver for a real Claude Code MCP call, with an offline scripted API.

Run in a fresh loopback-only Linux network namespace. The fixture is not a
model or Claude backend. It emits one fixed tool request and one final text
response, and records the tool result the host forwards to it.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import threading

TOOLS = {"submit_proposal", "get_proposal_status", "withdraw_proposal"}
MODEL = "claude-sonnet-4-6"
TOKEN = "victor-offline-fixture-only"
MAX_REQUEST = 2 * 1024 * 1024


def message(block, stop_reason):
    return {"id": "msg_victor_synthetic", "type": "message", "role": "assistant",
            "model": MODEL, "content": [block], "stop_reason": stop_reason,
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


def stream_events(reply):
    stop_reason = reply["stop_reason"]
    block = reply["content"][0]
    start = {**reply, "content": [], "stop_reason": None,
             "usage": {"input_tokens": 1, "output_tokens": 0}}
    if block["type"] == "tool_use":
        initial = {**block, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
    else:
        initial = {**block, "text": ""}
        delta = {"type": "text_delta", "text": block["text"]}
    return [
        ("message_start", {"message": start}),
        ("content_block_start", {"index": 0, "content_block": initial}),
        ("content_block_delta", {"index": 0, "delta": delta}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": stop_reason, "stop_sequence": None},
                           "usage": {"output_tokens": 1}}),
        ("message_stop", {}),
    ]


class Script:
    def __init__(self, tool, arguments):
        if tool not in TOOLS:
            raise ValueError("Tool not permitted in this fixture")
        self.tool = "mcp__victor_fleet__" + tool
        self.arguments = arguments
        self.calls = 0
        self.result = None

    def reply(self, request):
        if request["model"] != MODEL:
            raise ValueError("Wrong fixture model")
        self.calls += 1
        if self.calls == 1:
            if {tool["name"] for tool in request["tools"]} != {
                    "mcp__victor_fleet__" + tool for tool in TOOLS}:
                raise ValueError("Wrong tool catalog")
            return message({"type": "tool_use", "id": "toolu_victor_fixture",
                            "name": self.tool, "input": self.arguments}, "tool_use")
        if self.calls != 2:
            raise ValueError("Unexpected model request")
        last = request["messages"][-1]
        results = [item for item in last["content"] if item.get("type") == "tool_result"]
        if last["role"] != "user" or len(results) != 1 or results[0].get("tool_use_id") != "toolu_victor_fixture":
            raise ValueError("Tool result not correlated")
        self.result = results[0]
        return message({"type": "text", "text": "Synthetic fixture complete."}, "end_turn")


@contextmanager
def serve_script(script):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def payload(self, status, data, *, mime="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path.split("?", 1)[0] not in {"/v1/messages", "/v1/messages/count_tokens"}:
                self.send_error(404)
                return
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                self.send_error(401)
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= MAX_REQUEST:
                    raise ValueError("Invalid size")
                request = json.loads(self.rfile.read(n))
                if self.path.split("?", 1)[0].endswith("/count_tokens"):
                    self.payload(200, b'{"input_tokens":1}')
                    return
                reply = script.reply(request)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                self.payload(400, b'{"type":"error","error":{"type":"invalid_request_error","message":"Fixture transcript did not match"}}')
                return
            if request.get("stream"):
                data = "".join(f"event: {kind}\ndata: " + json.dumps({"type": kind, **body}) + "\n\n"
                               for kind, body in stream_events(reply))
                self.payload(200, data.encode(), mime="text/event-stream")
            else:
                self.payload(200, json.dumps(reply).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def call_claude(binary, work, gateway_env, gateway_python, tool, arguments):
    # Do not fall back to an ordinary networked subprocess. The command runner
    # must supply a disposable address space with loopback as its only interface.
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Claude fixture requires a loopback-only network namespace")
    work = Path(work).resolve()
    work.mkdir(mode=0o700)
    config = work / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"victor_fleet": {
        "type": "stdio", "command": str(gateway_python),
        "args": ["-m", "victorfleet.agent_gateway"], "env": gateway_env,
    }}}), encoding="utf-8")
    script = Script(tool, arguments)
    with serve_script(script) as endpoint:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "CLAUDE_CONFIG_DIR": str(work / "config"),
               "ANTHROPIC_BASE_URL": endpoint, "ANTHROPIC_AUTH_TOKEN": TOKEN,
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        args = [str(binary), "-p", "Run the synthetic gateway fixture.", "--model", MODEL,
                "--strict-mcp-config", "--mcp-config", str(config), "--setting-sources", "",
                "--no-session-persistence", "--max-turns", "3", "--tools", "",
                "--allowedTools", *sorted("mcp__victor_fleet__" + name for name in TOOLS)]
        run = subprocess.run(args, cwd=work, env=env, text=True, capture_output=True, timeout=35)
    if run.returncode or script.calls != 2 or script.result is None:
        raise RuntimeError("The Claude host did not complete the offline fixture transcript")
    return script.result
