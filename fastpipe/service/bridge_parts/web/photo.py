"""A client's enroll_photo command: a face from a photo, with no camera named."""
import json

from bridge_parts.cameras.files import unclaim
from bridge_parts.cameras.source import camera_source
from bridge_parts.core.config import STANDING
from bridge_parts.core.state import current, hub
from bridge_parts.web.start import launch


def photo_command(client, mine, msg):
    """Store the face in an upload (a short video of one photo) under a name. `mine` is the session this client
    started, or None; returned is what it is after the command.

    The photo goes into the session this client started, else into the one that runs, whoever started it: a photo
    touches none of its cameras. With none running, a session with no cameras is started for it, which belongs to
    this client like any session it starts and ends with it.

    Every outcome is one "photo" event to this client: "stored" with the label, or "refused" with the reason in
    "detail". It is sent from here when the command cannot be begun, else when the photo is done (photo.py)."""
    name, largest, upload = msg.get("name"), msg.get("largest", False), msg.get("upload")
    claims = []                     # the upload, protected from deletion until the photo holds it
    s = None
    try:
        if STANDING:
            raise ValueError("this service runs a fixed list of cameras (FP_CAMERAS), which takes no files")
        if not isinstance(name, str) or not name.strip() or not name.strip().isprintable():
            raise ValueError('"name" is the text the face is stored under, like an employee ID')
        if type(largest) is not bool:
            raise ValueError('"largest" is true or false')
        src = camera_source({"upload": upload}, claims)
        if src is None:
            raise ValueError('"upload" is the id POST /upload gave for the video of the photo')
        s = mine if mine and mine.alive else current()
        if s is None or not s.alive:
            s = mine = launch(client, 0, record=False)      # a photo is not somebody standing at a camera
            if s is None:
                raise ValueError("the pipeline could not be started")
        with hub:
            if not s.alive:
                raise ValueError("the pipeline stopped")
            s.photo_begin(client, src["url"], upload, name.strip()[:60], largest)
            claims = []             # the photo holds the upload now, and gives it up when it is done
    except ValueError as e:
        client.send(json.dumps({"event": "photo", "state": "refused",
                                "upload": upload if isinstance(upload, str) else None,
                                "name": name.strip()[:60] if isinstance(name, str) else None, "detail": str(e)}))
    finally:
        unclaim(claims)
    if s:
        s.settle()
    return mine
