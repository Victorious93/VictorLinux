"""Provider-neutral, proposal-only MCP gateway to the existing fleet coordinator."""
import hashlib
import hmac
import http.client
import json
import os
import re
import ssl
import stat

from .linux_worker import endpoint, WorkerError
from .protocol import ID_RE

MAX_REQUEST = 128 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
# Match the coordinator-generated ID, not the underlying UUID.
PLAN_ID = re.compile(r"plan-[0-9a-f]{12}")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{16,256}")


class GatewayError(RuntimeError):
    """Safe, bounded errors suitable for returning to a model."""


def load_credential(path):
    """Read only an owner-owned private regular file, never a symlink or pipe."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise GatewayError("Credential file must be private, owner-owned and regular")
            token = stream.read(258).decode("ascii").strip()
    except (OSError, UnicodeError):
        raise GatewayError("Cannot read private credential file") from None
    if not TOKEN.fullmatch(token):
        raise GatewayError("Invalid proposal credential format")
    return token


class ProposalClient:
    """Project-bound client; no arbitrary URLs, admin calls, execution or approval."""

    def __init__(self, url, fingerprint, project, credential):
        try:
            self.host, self.port = endpoint(url)
        except WorkerError:
            raise GatewayError("Use an explicit private HTTPS address and port") from None
        if not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint):
            raise GatewayError("Owner-verified certificate SHA-256 fingerprint required")
        if not ID_RE.fullmatch(project) or not TOKEN.fullmatch(credential):
            raise GatewayError("Invalid project or proposal credential")
        self.pin = fingerprint.lower()
        self.project = project
        self._credential = credential

    @classmethod
    def from_environment(cls):
        try:
            return cls(os.environ["VICTOR_AGENT_URL"],
                       os.environ["VICTOR_AGENT_CERT_SHA256"],
                       os.environ["VICTOR_AGENT_PROJECT"],
                       load_credential(os.environ["VICTOR_AGENT_CREDENTIAL_FILE"]))
        except KeyError:
            raise GatewayError("Set VICTOR_AGENT_URL, VICTOR_AGENT_CERT_SHA256, "
                               "VICTOR_AGENT_PROJECT and VICTOR_AGENT_CREDENTIAL_FILE") from None

    def submit(self, request_id, spec):
        if not isinstance(request_id, str) or not ID_RE.fullmatch(request_id):
            raise GatewayError("Supply a stable request_id (1–96 identifier characters)")
        if not isinstance(spec, dict) or set(spec) - {"title", "jobs"}:
            raise GatewayError("Spec accepts only title and jobs")
        jobs = spec.get("jobs")
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= 16:
            raise GatewayError("Supply 1–16 jobs")
        for job in jobs:
            if not isinstance(job, dict) or set(job) - {"key", "op", "args", "deps", "inputs", "deadline_s"}:
                raise GatewayError("Job contains unsupported fields")
        return self._request("POST", "/v1/client/plans",
                             {"project": self.project, "request_id": request_id, "spec": spec})

    @staticmethod
    def _plan_path(plan_id):
        if not isinstance(plan_id, str) or not PLAN_ID.fullmatch(plan_id):
            raise GatewayError("Invalid coordinator plan identifier")
        return "/v1/client/plans/" + plan_id

    def status(self, plan_id):
        return self._request("GET", self._plan_path(plan_id))

    def withdraw(self, plan_id):
        return self._request("POST", self._plan_path(plan_id) + "/withdraw", {})

    def _request(self, method, path, body=None):
        try:
            encoded = None if body is None else json.dumps(body, allow_nan=False,
                                                           separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise GatewayError("Proposal must be valid JSON") from None
        if encoded is not None and len(encoded) > MAX_REQUEST:
            raise GatewayError("Proposal exceeds 128 KiB")
        # Same trust model as the Linux worker: exact owner-pinned DER certificate
        # authenticated before sending ANY credential or application data.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        conn = http.client.HTTPSConnection(self.host, self.port, context=ctx, timeout=20)
        try:
            conn.connect()
            got = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(got, self.pin):
                raise GatewayError("Coordinator certificate pin mismatch; stop and verify independently")
            conn.request(method, path, encoded, {"Authorization": "Bearer " + self._credential,
                                                 "Content-Type": "application/json",
                                                 "Accept": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                if response.status == 409:
                    raise GatewayError("Request ID conflicts with an existing proposal; inspect before retrying")
                if response.status >= 500:
                    raise GatewayError("Coordinator unavailable; outcome unknown; retry only the identical request")
                raise GatewayError("Coordinator rejected request: HTTP " + str(response.status))
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise GatewayError("Response exceeds limit; outcome unknown")
            try:
                result = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                raise GatewayError("Invalid coordinator response; outcome unknown") from None
            if not isinstance(result, dict):
                raise GatewayError("Invalid coordinator response; outcome unknown")
            return result
        except (OSError, http.client.HTTPException):
            raise GatewayError("Coordinator connection interrupted; outcome unknown; retry only the identical request") from None
        finally:
            conn.close()


def build_server(client):
    # Keep this dependency optional: the OS and scheduler do not require MCP.
    from mcp.server import MCPServer
    server = MCPServer("VictorLinux Agent Gateway", version="0.1.0")

    @server.tool(structured_output=True)
    def submit_proposal(request_id: str, spec: dict) -> dict[str, object]:
        """Propose a scoped job DAG. Owner review is mandatory. Persist request_id before
        calling; after uncertainty retry only the exact same request. Never implies execution."""
        return client.submit(request_id, spec)

    @server.tool(structured_output=True)
    def get_proposal_status(plan_id: str) -> dict[str, object]:
        """Read the state of a proposal belonging to this client only."""
        return client.status(plan_id)

    @server.tool(structured_output=True)
    def withdraw_proposal(plan_id: str) -> dict[str, object]:
        """Withdraw your own still-proposed plan. Cannot cancel approved work."""
        return client.withdraw(plan_id)

    return server


def main():
    import sys
    try:
        client = ProposalClient.from_environment()
    except GatewayError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    build_server(client).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
