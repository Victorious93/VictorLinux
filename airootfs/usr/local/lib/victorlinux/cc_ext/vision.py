"""Vision tab data: which mmproj files exist, which one a model would use, and whether the running model can read pictures.

Read-only. Nothing is downloaded: projector files are the ones already on the owner's drives, in the model folders.
"""
import os

import victorcommon as tc
import vision


def state(app, q):
    s = tc.load_settings()
    models = tc.list_models(s["extra_model_dirs"])
    path = (q.get("model") or [s.get("model") or ""])[0]
    if path and path not in [m["path"] for m in models]:
        return 400, {"error": "path is not in a configured model directory"}
    choice = (q.get("mmproj") or [s.get("mmproj") or ""])[0]
    projectors = tc.list_projectors(s["extra_model_dirs"])
    out = {"model": path, "choice": choice, "projectors": projectors, "running": app.vision_status()}
    if not path:
        out.update(mode="none", mmproj=None, message="Select a model first.")
        return 200, out
    try:
        r = vision.resolve(path, choice, [p["path"] for p in projectors])
    except vision.VisionError as e:
        out.update(mode="error", mmproj=None, message=str(e))
        return 200, out
    d = vision.detect(path)
    out.update(mode=r["mode"], mmproj=r["mmproj"], message=r["message"], candidates=d["candidates"], ambiguous=d["ambiguous"])
    return 200, out


ROUTES = {("GET", "/api/vision/state"): state}
