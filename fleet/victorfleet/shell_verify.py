"""Bounded, explicit evidence check for a user-approved one-shot fleet shell.

This does not grant a permission or attest to a real physical device by itself:
only a live run against the user's paired phone can establish that evidence.
"""

MAX_CAPTURE_BYTES = 4096


class BoundedCapture:
    """Binary output stream compatible with desktop.run_oneshot, capped for safety."""

    def __init__(self, limit=MAX_CAPTURE_BYTES):
        self.limit = limit
        self.data = bytearray()
        self.overflow = False

    def write(self, value):
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("expected binary shell output")
        remaining = self.limit - len(self.data)
        self.data.extend(value[:max(0, remaining)])
        if len(value) > remaining:
            self.overflow = True
        return len(value)

    def flush(self):
        pass

    def getvalue(self):
        return bytes(self.data)


def verify_output(marker, stdout, stderr, exit_status):
    """Require the exact marker on stdout, no stderr and an actual zero exit."""
    expected = ("VICTOR-FLEET-VERIFY:" + marker + "\n").encode("ascii")
    return (
        exit_status == 0
        and not stdout.overflow
        and not stderr.overflow
        and stdout.getvalue() == expected
        and stderr.getvalue() == b""
    )
