"""Fetch one job input from the coordinator into a private staging directory.

Not wired into the worker: it still refuses every assignment that lists inputs. The reference must come
from the coordinator's own assignment, which is what names the size and SHA-256 that are enforced.
"""
import hashlib
import http.client
import os
import uuid

from .linux_worker import ConnectionLost, WorkerError, private_directory
from .protocol import ID_RE, ProtocolError, validate_artifact_ref

MAX_INPUT = 16 * 1024 * 1024


def fetch_input(transport, ref, directory, max_bytes=MAX_INPUT):
    """Download ref into directory and return its path; nothing is left behind unless every check passes.

    ConnectionLost means try again. Any other WorkerError means this input must not be used.
    """
    try:
        validate_artifact_ref(ref)
    except ProtocolError:
        raise WorkerError("Invalid input reference") from None
    artifact, size = ref.get("artifact_id"), ref["size"]
    if not isinstance(artifact, str) or not ID_RE.fullmatch(artifact):
        raise WorkerError("Invalid input reference")
    if type(size) is not int or not 0 <= size <= max_bytes:
        raise WorkerError("Input is larger than this worker accepts")
    staging = private_directory(directory)
    target = staging / ref["name"]
    if os.path.lexists(target):
        raise WorkerError("Input name is already staged")
    partial = staging / (".partial-" + uuid.uuid4().hex)
    c = transport.connection()
    try:
        transport.connect_pinned(c)
        c.request("GET", "/v1/artifacts/" + artifact,
                  headers={"Authorization": "Bearer " + (transport.credential or "")})
        response = c.getresponse()
        if response.status >= 500:
            raise ConnectionLost("Coordinator unavailable")
        if response.status != 200:
            raise WorkerError("Coordinator refused the input: HTTP " + str(response.status))
        digest, got = hashlib.sha256(), 0
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                got += len(chunk)
                if got > size:
                    raise WorkerError("Input is longer than the assignment declared")
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if got < size:
            raise ConnectionLost("Input download was cut short")
        if digest.hexdigest() != ref["sha256"]:
            raise WorkerError("Input SHA-256 does not match the assignment")
        os.rename(partial, target)
        return target
    except (ConnectionError, TimeoutError, http.client.HTTPException) as e:
        raise ConnectionLost("Coordinator connection interrupted") from e
    finally:
        c.close()
        partial.unlink(missing_ok=True)
