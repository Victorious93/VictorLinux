"""Debian edition adapter for optional remote storage.

The logic lives in victorremote.py, the same module the Arch edition uses (copied into this edition at build time by
build.sh). This adapter only tells it where the Debian edition keeps its data: the active data root behind
/run/victor/root (a VICTORDATA partition or a temporary session). Remote storage is file storage only and is never used
for AI inference or as a model fallback.
"""
import os

from .common import ROOT_LINK

try:
    import victorremote as vr
except ImportError:                                   # shared module missing: the feature is simply unavailable
    vr = None


def data_root():
    """The active Debian data root, or None when no VICTORDATA partition or temporary session is active."""
    env = os.environ.get("VICTOR_DATA")
    if env:
        return env
    if os.path.isdir(ROOT_LINK):
        return os.path.realpath(ROOT_LINK)
    return None


def module():
    """The shared remote-storage module, bound to the Debian data root."""
    if vr is None:
        return None
    vr.state_root = data_root
    return vr


def inference_refusal(path):
    """Refusal message when a path is on remote storage (or any network filesystem), else None.
    Never raises: a missing or broken optional module never blocks local models."""
    try:
        m = module()
        return m.inference_refusal(path) if m is not None and path else None
    except Exception:  # noqa: BLE001
        return None


def is_remote_path(path):
    try:
        m = module()
        return bool(m is not None and path and m.is_remote_path(path))
    except Exception:  # noqa: BLE001
        return False
