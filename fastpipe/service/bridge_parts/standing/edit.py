"""Clients change the camera list of the standing session (FP_CAMERAS_EDIT)."""
import json

from bridge_parts.cameras.listfile import camera_list, check_cameras, save_cameras
from bridge_parts.cameras.source import slot
from bridge_parts.core import state
from bridge_parts.core.config import CAMERAS_FILE, MAX_CAMS
from bridge_parts.core.log import log
from bridge_parts.core.state import current, hub, session_lock
from bridge_parts.sessions.control import session_event
from bridge_parts.sessions.video import video_event
from bridge_parts.standing.run import edit_lock, standing_session, standing_wake


# Changing the camera list (FP_CAMERAS_EDIT). A client sends camera_add or camera_remove; the bridge
#   - checks the new list as it checks the file at start (address, id, no id twice, at most FP_MAX_CAMS cameras);
#   - writes the file. If that fails the client gets an error and nothing has changed;
#   - puts a new standing session in place of the running one and stops fastpipe; run_standing starts it again at
#     once, with the new list. The cameras keep their zones. The stored faces go with fastpipe, so their names are
#     cleared, and frame numbers and track ids start again. Every video subscription ends (the slots may mean other
#     cameras now); a page asks again when it has the new "session" event.
# Every viewer gets {"event":"stopped","code":null,"restart_s":0,"reason":...} (when cameras were running) and a new
# "session" event; the client that asked also gets {"event":"cameras_saved","cams":N}.
# A camera has no slot of its own: removing one moves the cameras after it one slot down, and a camera without an id
# is then reported under its new place in the list.
def edit_cameras(client, what, msg):
    """Carry out a client's camera_add or camera_remove. ValueError when it cannot be done; nothing has changed then."""
    with edit_lock:
        with hub:
            old = current()
            cams = camera_list(old)
        if what == "camera_add":
            if msg.get("clip") is not None or msg.get("upload") is not None:
                raise ValueError("camera_add takes rtsp:// cameras only; a clip or an upload is for a client's own session")
            if len(cams) >= MAX_CAMS:
                raise ValueError(f"the camera list is full: it holds {MAX_CAMS} cameras (FP_MAX_CAMS sets the limit)")
            if msg.get("url") is None:
                raise ValueError('camera_add takes the address: {"op":"camera_add","url":"rtsp://...","id":"gate"}')
            cams.append({"url": msg["url"], "id": msg.get("id"), "zones": msg.get("zones")})
        else:
            cam = slot(msg, old)
            if msg.get("id") is not None and msg["id"] != old.ids[cam]:
                raise ValueError("the camera list has changed since this page read it: nothing was removed")
            del cams[cam]
        cams = check_cameras(cams)
        try:
            save_cameras(CAMERAS_FILE, cams)
        except OSError as e:
            raise ValueError(f"the camera list could not be saved ({e.strerror or e}): nothing was changed") from None
        with hub:
            ended = [(cam, c) for cam, subs in sorted(old.video.items()) for c in subs]
            old.gone = True
            new = standing_session(cams, old)
            with session_lock:
                state.session = new
            for cam, c in ended:
                c.send(video_event(cam, "off", "the camera list was changed"))
            if old.cams:
                new.send(json.dumps({"event": "stopped", "code": None, "restart_s": 0,
                                     "reason": "The camera list was changed. The pipeline is started again with it."
                                     if cams else "The camera list is empty now. The pipeline is stopped."}))
            new.send(session_event(new))
        log(f"camera list changed by a client ({what}): {len(cams)} cameras ({', '.join(new.ids)}), saved")
        old.stop()
        standing_wake.set()
    client.send(json.dumps({"event": "cameras_saved", "cams": len(cams)}))


def save_zones():
    """Write the camera list with the zones as they are now (FP_CAMERAS_EDIT: a client set zones). OSError when the
    file cannot be written; the zones are in use all the same."""
    with edit_lock:
        with hub:
            cams = camera_list(current())
        save_cameras(CAMERAS_FILE, cams)
