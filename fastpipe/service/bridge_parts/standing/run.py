"""The standing session (FP_CAMERAS): the bridge starts fastpipe by itself and starts it again when it exits."""
import json
import threading
import time

from bridge_parts.core import state
from bridge_parts.core.config import RESTART_OK_S, RESTART_S, SELFCHECK, SELFCHECK_TIMEOUT_S
from bridge_parts.core.log import log
from bridge_parts.core.state import current, hub, presence, session_lock
from bridge_parts.health.selfcheck import selfcheck_done
from bridge_parts.sessions.control import session_event
from bridge_parts.sessions.session import Session


def standing_session(cameras, old=None):
    """A standing session for this camera list, not started yet. `old` is the standing session it takes the place of
    (a client changed the list): the records GET /presence has finished stay, the slots get their new cameras. The
    caller holds hub when there is an `old`."""
    s = Session(len(cameras), None, 1.0, [{"url": c["url"], "id": c["id"]} for c in cameras], fresh=old is None)
    if old:
        presence.finish_open()      # a slot means another camera from here on
        for label in old.names:
            presence.set_name(label, None)
    for i in range(max(len(cameras), old.cams if old else 0)):
        c = cameras[i] if i < len(cameras) else None
        presence.set_camera(i, c and c["id"])
        presence.set_zones(i, c["zones"] if c else [])
        if c and c["zones"]:
            s.zones[i] = c["zones"]
    return s


standing_wake = threading.Event()   # the camera list was changed: run_standing looks at the session again at once
# Held while the camera list is changed, and by run_standing while it starts fastpipe: so fastpipe is never started
# for a list that has just been replaced. Also the order in which the file is written.
edit_lock = threading.Lock()


# The standing session (FP_CAMERAS). The bridge starts fastpipe by itself, after the start-up self-check when that is
# on, and starts it again whenever it exits:
#   - after 2 seconds the first time, then 4, 8, 16, and every 30 seconds from then on;
#   - once a run has returned results for FP_RESTART_OK_S seconds (60), the next wait is 2 seconds again.
# A run that cannot be started at all counts like one that exited. What carries over to the next run: the cameras,
# the zones as last set (by the file or by a client) and the video subscriptions. What does not: the stored faces,
# so their names are cleared, and frame numbers and track ids, which start again.
# The viewers get {"event":"stopped","code":<exit code or null>,"restart_s":<wait>,"reason":<text>} and then a new
# "session" event (ready false, no names). When fastpipe is up again its own ready, camera and zones events follow.
# When a client changed the camera list (edit_cameras), fastpipe is started at once and the waits begin at 2 seconds
# again. With an empty list nothing runs until a client adds a camera.
def run_standing():
    if SELFCHECK:           # one fastpipe at a time on the GPU: let the start-up self-check finish
        selfcheck_done.wait(SELFCHECK_TIMEOUT_S + 30)
    step = 0
    while True:
        code = why = None
        with edit_lock:
            standing_wake.clear()       # every change so far shows in the session read next
            s = current()
            if s is None or s.quit:     # the bridge is shutting down
                return
            if s.cams:
                try:
                    s.launch()
                except OSError as e:
                    why = f"fastpipe could not be started ({e.strerror or e})"
        if not s.cams:                  # an empty camera list: nothing to run until a client adds a camera
            standing_wake.wait()
            step = 0
            continue
        if why is None:
            s.done.wait()
            if s.quit:                  # stopped on purpose: the bridge shuts down, or the camera list was changed
                step = 0
                continue
            code = s.proc.returncode
            why = f"fastpipe exited with code {code}"
            if s.t_first is not None and s.t_out - s.t_first >= RESTART_OK_S:
                step = 0                # that run worked: the next wait is the short one again
        wait = RESTART_S[min(step, len(RESTART_S) - 1)]
        step += 1
        with hub:
            with session_lock:
                mine = state.session is s
            if mine:
                presence.finish_open()  # the last seconds of this run keep the names they were seen under
                for label in s.names:
                    presence.set_name(label, None)
                nxt = Session(s.cams, None, s.zoom, s.sources, prev=s)
                nxt.t_next, nxt.why = time.monotonic() + wait, why
                with session_lock:
                    mine = state.session is s
                    if mine:
                        state.session = nxt
            if mine:
                nxt.send(json.dumps({"event": "stopped", "code": code, "restart_s": wait,
                                     "reason": f"The pipeline stopped ({why}). It is started again in {wait} s."}))
                nxt.send(session_event(nxt))
        if not mine:                    # the camera list was changed, or the bridge shuts down: look again
            step = 0
            continue
        log(f"{why}; starting it again in {wait} s (restart {nxt.restarts})")
        standing_wake.wait(wait)
