"""Ending the session, and describing the standing session to a viewer."""
import json

from bridge_parts.cameras.files import drop_uploads
from bridge_parts.core import state
from bridge_parts.core.config import CAMERAS_EDIT, VIDEO
from bridge_parts.core.state import session_lock


def stop_session(reason=None, new=None, by=None):
    """Stop the session, and put `new` in its place if one is given. The client that owned it is told `reason`,
    unless it is `by`, the client that asked for this."""
    with session_lock:
        s, state.session = state.session, new
    if s:
        if reason and s.alive and s.owner is not by:    # tell the page that owned it why its boxes stop
            s.send(json.dumps({"event": "stopped", "code": 0, "reason": reason}))
        s.stop()
        drop_uploads([f["upload"] for f in s.files if f and "upload" in f])     # the uploads it played go with it


def session_event(s):
    """The standing session as a viewer needs to know it: sent when the viewer connects, and to every viewer when
    fastpipe has stopped. No camera addresses. The caller holds hub."""
    idle = {"state": "connecting" if s.alive else "offline", "w": 0, "h": 0, "fps": 0, "codec": "",
            "detail": "" if s.alive else "the pipeline is not running"}
    return json.dumps({"event": "session", "standing": True, "editable": CAMERAS_EDIT, "video": VIDEO,
                       "ready": s.alive and s.ready, "cams": s.cams,
                       "cameras": [dict({"cam": i, "id": s.ids[i]}, **(s.net[i] or idle)) for i in range(s.cams)],
                       "zones": {str(cam): z for cam, z in sorted(s.zones.items()) if z},
                       "names": {str(label): name for label, name in sorted(s.names.items())}})
