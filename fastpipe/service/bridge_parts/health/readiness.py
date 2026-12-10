"""GET /readyz: can a session run, and is the running one answering?"""
import time

from bridge_parts.core import state
from bridge_parts.core.config import DET, ENGINES, REC, STALL_S, START_GRACE_S
from bridge_parts.core.state import current
from bridge_parts.health.checks import check_binary, check_file, check_libraries, check_thresholds, thr_path
from bridge_parts.health.gpu import gpu_probe
from bridge_parts.health.selfcheck import selfcheck


def check_session(now):
    s = current()
    if s is None:
        return {"ok": True, "state": "idle", "detail": "no session"}
    r = {"ok": True, "state": "running", "detail": "", "cams": s.cams, "age_s": round(now - s.t_start, 1),
         "frames_in": s.frames_in, "results_out": s.results_out,
         "last_result_age_s": None if s.t_out is None else round(now - s.t_out, 1), "unanswered_s": 0.0}
    if not s.owner:
        r.update(standing=True, restarts=s.restarts)
        if not s.cams:      # FP_CAMERAS_EDIT and no camera yet: nothing to run
            r.update(state="idle", detail="the camera list is empty")
            r["cameras"] = []
            return r
    # network cameras, without their addresses (those may carry passwords). An offline camera does not fail the probe:
    # restarting the service would not bring a camera back.
    r["cameras"] = [dict({"cam": i, "id": s.ids[i]}, **(s.net[i] or {"state": "connecting"}))
                    for i, u in enumerate(s.urls) if u and s.record]
    proc, t_next = s.proc, s.t_next
    if proc is None:        # the standing session while fastpipe is not running
        if t_next is None:
            r.update(state="starting", detail="fastpipe has not been started yet")
        else:
            r.update(ok=False, state="restarting",
                     detail=f"{s.why}; it is started again in {max(0.0, t_next - now):.0f} s")
        return r
    code = proc.poll()
    t_wait = s.t_wait
    if code is not None:
        r.update(ok=False, state="exited", exit_code=code, detail=f"fastpipe exited with code {code}")
    elif not s.ready:
        late = now - s.t_start > START_GRACE_S
        r.update(ok=not late, state="starting",
                 detail=f"fastpipe has not reported ready for {now - s.t_start:.0f} s (grace {START_GRACE_S:g} s)")
    else:
        # how long frames have kept going in since the first one that no result followed
        waited = max(0.0, s.t_in - t_wait) if t_wait is not None else 0.0
        r["unanswered_s"] = round(waited, 1)
        # a network camera that is online sends frames by itself: how long since it came online or the last result
        t_net = s.t_net
        quiet = now - max(s.t_out or 0.0, t_net) if t_net is not None else 0.0
        if waited > STALL_S:
            r.update(ok=False, state="stalled",
                     detail=f"frames went in for {waited:.0f} s and no result came back (limit {STALL_S:g} s)")
        elif quiet > STALL_S:
            r.update(ok=False, state="stalled", unanswered_s=round(quiet, 1),
                     detail=f"a network camera is online and no result came back for {quiet:.0f} s (limit {STALL_S:g} s)")
        else:
            r["detail"] = "fastpipe is ready" if s.t_out is None else "results are arriving"
    return r


# The readiness rules. Every check must pass for 200; one failure gives 503.
#   binary          FP_BIN is a file this user may execute.
#   libraries       the loader finds every shared library FP_BIN needs (ldd). A good answer is reused for 5 minutes,
#                   a bad one for 10 s. Fails when TensorRT is neither in the image nor mounted from the host.
#   det_engine      FP_ENGINES/det_r384_fp16.plan is a readable file that is not empty.
#   rec_engine      FP_ENGINES/FP_REC, the same.
#   rec_thresholds  the .thr file beside the recogniser engine holds match_thr and unknown_thr.
#   gpu             nvidia-smi lists a GPU. One answer is reused for FP_GPU_CACHE_S seconds (10). No answer within
#                   FP_GPU_TIMEOUT_S seconds (5) fails. This shows the driver answers, not that CUDA or NVDEC work.
#   selfcheck       passes when off (the default). With FP_SELFCHECK=1 it fails while the one start-up engine load
#                   runs, and stays failed until the bridge restarts if that load failed.
#   session         idle      no session is open: passes.
#                   starting  fastpipe runs but has not reported ready: passes for FP_START_GRACE_S seconds (60).
#                   running   fastpipe reported ready: passes. No frames going in is not a failure, and neither is
#                             a network camera that is offline (it is listed under "cameras").
#                   stalled   frames kept going in for more than FP_STALL_S seconds (10) since the first frame that
#                             no result followed: fails. A gap of more than 2 s between frames restarts that clock.
#                             Also: a network camera is online and no result came back for FP_STALL_S seconds.
#                   exited    fastpipe ended on its own while the session was open: fails until that session is
#                             closed (the page sends stop or start, or disconnects).
#                   The standing session (FP_CAMERAS) is idle only while its camera list is empty, which
#                   FP_CAMERAS_EDIT allows. It adds "standing": true and "restarts": how often fastpipe has ended
#                   and been set to start again since the list last changed, and has one more state:
#                   restarting  fastpipe ended, or could not be started, and the wait before the next start runs:
#                             fails. `detail` says why and how long the wait still is.
# The file checks are read from disk on every request. Only the GPU answer is cached.
def readiness():
    now = time.monotonic()
    rec = f"{ENGINES}/{REC}"
    checks = {
        "binary": check_binary(),
        "libraries": check_libraries(),
        "det_engine": check_file(f"{ENGINES}/{DET}"),
        "rec_engine": check_file(rec),
        "rec_thresholds": check_thresholds(thr_path(rec)),
        "gpu": gpu_probe.get(),
        "selfcheck": {"ok": selfcheck["state"] in ("off", "passed"), "state": selfcheck["state"],
                      "detail": selfcheck["detail"]},
        "session": check_session(now),
    }
    failed = [name for name, c in checks.items() if not c["ok"]]
    out = {"ready": not failed, "failed": failed, "checks": checks}
    if state.faces is not None:       # not a check: a session runs without the database, it only forgets its faces
        out["faces"] = state.faces.status()
    return out
