"""The text messages of a client: the "op" commands of GET /ws (bridge.py lists them)."""
import json

from bridge_parts.cameras.files import drop_uploads, unclaim
from bridge_parts.cameras.source import camera_source, slot
from bridge_parts.cameras.zones import zone_defs
from bridge_parts.core import state
from bridge_parts.core.config import CAMERAS_EDIT, LABELS, STANDING, VIDEO
from bridge_parts.core.log import log
from bridge_parts.core.state import current, hub, session_lock
from bridge_parts.sessions.control import stop_session
from bridge_parts.sessions.video import video_event
from bridge_parts.standing.edit import edit_cameras, save_zones
from bridge_parts.web.photo import photo_command
from bridge_parts.web.start import start


def command(client, mine, data):
    """Carry out one text message of a client. `mine` is the session that client started, or None; returned is what
    it is after the command. A message that cannot be carried out is answered with an error event (camera and video
    answer with their own event, state "rejected") and changes nothing."""
    try:
        msg = json.loads(data.decode())
        what = msg.get("op") if isinstance(msg, dict) else None
        if not isinstance(what, str):
            raise ValueError
    except (ValueError, RecursionError):
        client.send(json.dumps({"event": "error",
                                "message": 'a command is one JSON object with an "op", like {"op":"stop"}'}))
        return mine
    s = None                        # the session this command queued control lines for
    keep = False                    # zones were set and the camera list is the bridge's to write: save them
    try:
        if what == "results":
            on = msg.get("on")
            if type(on) is not bool:
                raise ValueError('results takes true or false: {"op":"results","on":false}')
            with hub:               # order the acknowledgment with respect to frame results in this client's queue
                client.wants_results = on
                client.send(json.dumps({"event": "results", "on": on}))
            return mine
        if STANDING and what in ("start", "stop", "camera"):
            raise ValueError(f'"{what}" is not available: this service runs a fixed list of cameras (FP_CAMERAS). '
                             'A client can send results, zones, enroll, forget and video'
                             + (", and camera_add and camera_remove to change the list." if CAMERAS_EDIT else "."))
        if what in ("camera_add", "camera_remove"):
            if not CAMERAS_EDIT:
                raise ValueError(f'"{what}" is not available: the service changes its camera list for clients only '
                                 'when it runs with FP_CAMERAS=<file> and FP_CAMERAS_EDIT=1')
            edit_cameras(client, what, msg)
            return mine
        if what == "start":
            return start(client, mine, msg)
        if what == "enroll_photo":  # answers with a photo event of its own, whatever happens
            return photo_command(client, mine, msg)
        if what == "stop":          # ends the session this client started, never another client's
            if mine:
                with session_lock:
                    cur = state.session is mine
                if cur:
                    stop_session()
            client.send(json.dumps({"event": "stopped", "code": 0}))
            return None
        if what == "camera":
            try:
                if not (mine and mine.alive):
                    raise ValueError("no session is running: send start first")
                s = mine
                claims = []
                try:
                    src = camera_source({k: msg.get(k) for k in ("url", "clip", "upload", "id")}, claims) \
                        or {"url": None, "id": None, "file": None}
                    before = mine.camera(slot(msg, mine), src["url"], src["id"], src["file"])
                finally:
                    unclaim(claims)
                if before and "upload" in before:
                    drop_uploads([before["upload"]])
            except ValueError as e:         # the session goes on; only this request failed
                cam = msg.get("cam")
                client.send(json.dumps({"event": "camera", "cam": cam if type(cam) is int else None,
                                        "state": "rejected", "detail": str(e)}))
        elif what in ("zones", "enroll"):
            with hub:
                s = current() if STANDING else mine
                if s is None or not (s.alive or STANDING):
                    raise ValueError("no session is running: send start first")
                cam = slot(msg, s)
                if what == "zones":         # kept while fastpipe is down, and given to it when it is ready
                    s.set_zones(cam, zone_defs(msg.get("zones")))
                    keep = CAMERAS_EDIT
                else:
                    track, label, name = msg.get("track"), msg.get("label"), msg.get("name")
                    if type(track) is not int or not 0 <= track < 1 << 32:
                        raise ValueError('"track" is the track number of a face, taken from a result')
                    if type(label) is not int or not 0 <= label < LABELS:
                        raise ValueError(f'"label" is a number from 0 to {LABELS - 1}')
                    if name is not None and not isinstance(name, str):
                        raise ValueError('"name" is text')
                    if not s.alive:
                        raise ValueError("the pipeline is not running: it is being started again")
                    s.enroll(cam, track, label, name.strip()[:60] if name else None, msg.get("combine") is True)
                    person = msg.get("person_name")
                    if name and isinstance(person, str) and person.strip() and state.faces is not None:
                        # ponytail: written even if this face is then not stored; POST /people writes it after
                        state.faces.person(name.strip()[:60], person.strip()[:200])
        elif what == "forget":
            label = msg.get("label")
            if type(label) is not int or not 0 <= label < LABELS:
                raise ValueError(f'"label" is a number from 0 to {LABELS - 1}')
            with hub:
                s = current() if STANDING else mine
                if s is None or not (s.alive or STANDING):
                    raise ValueError("no session is running: send start first")
                s.forget(label)
        elif what == "video":
            cam, on = msg.get("cam"), msg.get("on")
            if type(cam) is not int or type(on) is not bool:
                raise ValueError('video takes a camera slot and true or false: {"op":"video","cam":0,"on":true}')
            with hub:
                s = current() if STANDING else mine
                why = ""
                if s is None or not (s.alive or STANDING):
                    s, why = None, "no session is running"
                elif not 0 <= cam < s.cams:
                    why = f"this session has camera slots 0 to {s.cams - 1}"
                elif on and VIDEO == "raw" and not s.urls[cam]:
                    why = "this camera slot takes pushed video; only an IP camera's video can be had"
                elif on and VIDEO == "raw" and s.files[cam]:
                    why = "this camera slot plays a file; only an IP camera's own video can be had"
                elif on and cam in s.video_failed:
                    why = s.video_failed[cam]
                else:
                    s.set_video(client, cam, on)
                client.send(video_event(cam, "rejected" if why else "on" if on else "off", why))
        else:
            raise ValueError('unknown "op": the commands are start, stop, camera, zones, enroll, enroll_photo, forget, '
                             'video, results, camera_add and camera_remove')
    except ValueError as e:
        client.send(json.dumps({"event": "error", "message": str(e)}))
        return mine
    if keep:
        try:
            save_zones()
        except OSError as e:
            log("the camera list could not be saved:", e.strerror or e)
            client.send(json.dumps({"event": "error", "message": "the zones are in use, but the camera list could not "
                                                                 f"be saved ({e.strerror or e})"}))
    if s:
        s.settle()
    return mine
