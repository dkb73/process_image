"""POST /people: a person from a photo."""
import os
import shutil
import socket
import tempfile
import threading
import urllib.parse

from bridge_parts.core import state
from bridge_parts.core.config import HOST, PHOTO_MAX, PORT, STANDING
from bridge_parts.core.log import log
from bridge_parts.core.state import current

people_lock = threading.Lock()


class PeopleRoute:
    """The part of Handler that takes a photo and stores the face in it."""

    def _people(self):
        """POST /people: see the top of bridge.py. Nothing here holds hub."""
        if self.headers.get("X-FP-Upload") != "1":
            return self._json(403, {"error": "the request needs the header X-FP-Upload: 1"})
        if STANDING:
            return self._json(409, {"error": "this service runs a fixed list of cameras (FP_CAMERAS): start it without "
                                             "the list to add people from photos"})
        if state.faces is None or state.faces.status()["state"] != "ready":
            return self._json(503, {"error": "people are kept in the database, and it is not ready (FP_DB, FP_FACE_KEY; "
                                             "GET /readyz says more)"})
        if not shutil.which("ffmpeg"):
            return self._json(503, {"error": "the ffmpeg program is not installed on the server"})
        try:
            who = urllib.parse.unquote(self.headers.get("X-FP-Employee-Id") or "", errors="strict")
            name = urllib.parse.unquote(self.headers.get("X-FP-Person-Name") or "", errors="strict")
        except UnicodeDecodeError:
            who = name = ""
        if not (0 < len(who) <= 60 and 0 < len(name) <= 200 and who.isprintable() and name.isprintable()
                and who == who.strip() and name == name.strip()):
            return self._json(400, {"error": "X-FP-Employee-Id (1 to 60 characters) and X-FP-Person-Name (1 to 200) are "
                                             "needed, percent-encoded UTF-8"})
        try:
            size = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._json(411, {"error": "the request needs a Content-Length (the photo's size)"})
        if not 0 < size <= PHOTO_MAX:
            return self._json(413 if size > 0 else 400, {"error": f"the photo is 1 byte to {PHOTO_MAX >> 20} MB"})
        self.connection.settimeout(60)
        try:
            photo = self.rfile.read(size)
        except (socket.timeout, ConnectionError):
            photo = b""
        finally:
            self.connection.settimeout(None)
        if len(photo) != size:
            return self._json(400, {"error": "the body ended before Content-Length bytes"})
        ext = ".jpg" if photo.startswith(b"\xff\xd8\xff") else ".png" if photo.startswith(b"\x89PNG\r\n\x1a\n") else None
        if not ext:
            return self._json(415, {"error": "the photo must be a JPEG or a PNG file"})
        import enroll_photo         # standard library only; it talks to this service like any client
        with people_lock:           # one at a time: each one runs a session of its own
            s = current()
            if s is not None and s.alive:
                return self._json(409, {"error": "a session is running: stop it first"})
            with tempfile.TemporaryDirectory(prefix="fpperson") as d:
                path = os.path.join(d, "photo" + ext)
                with open(path, "wb") as f:
                    f.write(photo)
                try:
                    label = enroll_photo.enroll("127.0.0.1" if HOST == "0.0.0.0" else HOST, PORT, path, who,
                                                "largest=1" in self.path.partition("?")[2].split("&"))
                except enroll_photo.Refused as e:
                    return self._json(422, {"error": str(e)})
                except (OSError, SystemExit) as e:
                    return self._json(500, {"error": f"the photo could not be processed ({type(e).__name__})"})
            state.faces.person(who, name)     # after the face: faces.py made the person's row with it
        log("a person was added from a photo")
        return self._json(200, {"employee_id": who, "name": name, "label": label})
