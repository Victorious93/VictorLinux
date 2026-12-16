"""Upload one result file from a Linux worker to the coordinator for its current attempt.

The opt-in linux.copy_input worker operation uses this helper after refreshing its attempt; other worker operations do not upload.
The coordinator decides whether the attempt is still current (stale, cancelled or foreign attempts get a 4xx);
this module only makes sure a local file is read safely, hashed from the exact bytes sent, and that the
coordinator's answer agrees with what was sent.
"""
import hashlib
import http.client
import json
import os
import stat
import urllib.parse

from .linux_worker import ConnectionLost, WorkerError
from .protocol import ID_RE, ProtocolError, validate_artifact_ref

MAX_OUTPUT = 16 * 1024 * 1024


def upload_output(transport, job_id, attempt, path, name=None, max_bytes=MAX_OUTPUT):
    """PUT the file at path as artifact `name` (default: its basename) and return the coordinator's artifact id.

    Refuses symlinks, non-regular files, oversize files and unsafe names before any connection.
    ConnectionLost means try again (re-sending replaces the same attempt/name artifact on the coordinator).
    Any other WorkerError means this upload was refused or must not be trusted.

    Known limit: the coordinator refuses a stale/foreign attempt before it reads the body and then closes the
    socket, so the client can see a connection reset instead of the 4xx. A refusal can therefore surface as
    ConnectionLost; callers must bound their retries and re-check the attempt with the coordinator.
    """
    if not isinstance(job_id, str) or not ID_RE.fullmatch(job_id) or type(attempt) is not int or attempt < 1:
        raise WorkerError("Invalid job or attempt")
    # This override may only lower the worker's fixed read limit.
    if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_OUTPUT:
        raise WorkerError("Invalid output size limit")
    name = os.path.basename(os.fspath(path)) if name is None else name
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise WorkerError("Output file cannot be opened") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise WorkerError("Output must be a regular file")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as f:
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise WorkerError("Output is larger than this worker uploads")
    sha = hashlib.sha256(data).hexdigest()
    try:
        validate_artifact_ref({"name": name, "size": len(data), "sha256": sha})
    except ProtocolError:
        raise WorkerError("Invalid output name") from None
    url = "/v1/artifacts/%s/%d/%s?sha256=%s" % (urllib.parse.quote(job_id, safe=""), attempt,
                                                 urllib.parse.quote(name, safe=""), sha)
    c = transport.connection()
    try:
        transport.connect_pinned(c)
        c.request("PUT", url, data, {"Authorization": "Bearer " + (transport.credential or ""),
                                     "Content-Type": "application/octet-stream"})
        response = c.getresponse()
        body = response.read(65537)
        if response.status >= 500:
            raise ConnectionLost("Coordinator unavailable")
        if response.status != 200:
            raise WorkerError("Coordinator refused the output: HTTP " + str(response.status))
        try:
            answer = json.loads(body)
        except ValueError:
            answer = None
        if (not isinstance(answer, dict) or answer.get("sha256") != sha or answer.get("size") != len(data)
                or not isinstance(answer.get("artifact_id"), str) or not ID_RE.fullmatch(answer["artifact_id"])):
            raise WorkerError("Coordinator's answer does not match the uploaded output")
        return answer["artifact_id"]
    except (ConnectionError, TimeoutError, http.client.HTTPException) as e:
        raise ConnectionLost("Coordinator connection interrupted") from e
    finally:
        c.close()
