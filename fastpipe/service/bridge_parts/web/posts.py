"""POST /upload: a video file a session can then play as a camera. POST /people is passed on to people.py."""
import os
import socket
import tempfile

from bridge_parts.cameras import files
from bridge_parts.cameras.files import uploads, uploads_in_use, uploads_lock
from bridge_parts.core.config import STANDING, UPLOAD_EXTS, UPLOAD_KEEP, UPLOAD_MAX, UPLOADS
from bridge_parts.core.log import log


class PostRoutes:
    """The part of Handler that answers POST."""

    def do_POST(self):
        """POST /upload: see the top of bridge.py. The body may stay unread when a request is refused, so the
        connection always ends after the answer. Nothing here holds hub."""
        self.close_connection = True
        if self.path.split("?")[0] == "/people":
            return self._people()
        if self.path.split("?")[0] != "/upload":
            return self._json(404, {"error": "not found"})
        if self.headers.get("X-FP-Upload") != "1":
            return self._json(403, {"error": "an upload needs the header X-FP-Upload: 1"})
        if STANDING:
            return self._json(409, {"error": "this service runs a fixed list of cameras (FP_CAMERAS): it takes no uploads"})
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length") is None:
            return self._json(411, {"error": "the request needs a Content-Length (the file's size)"})
        try:
            size = int(self.headers["Content-Length"])
            if size < 1:
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "Content-Length is the size of the file in bytes, and the file is not empty"})
        if size > UPLOAD_MAX:
            return self._json(413, {"error": f"the file is larger than {UPLOAD_MAX / (1 << 20):g} MB (FP_UPLOAD_MAX_MB)"})
        name = self.headers.get("X-FP-Name")
        ext = "mp4" if name is None else os.path.splitext(name)[1][1:].lower()
        if ext not in UPLOAD_EXTS:
            return self._json(415, {"error": "the file must be one of: " + ", ".join(UPLOAD_EXTS)})
        with uploads_lock:      # room for one more: the oldest upload that no session plays makes way
            for u in [u for u in uploads if not os.path.exists(os.path.join(UPLOADS, u))]:
                del uploads[u]          # a file somebody removed is not stored any more
            while len(uploads) + files.uploads_busy >= UPLOAD_KEEP:
                used = uploads_in_use()
                old = next((u for u in uploads if u not in used), None)
                if old is None:
                    return self._json(409, {"error": f"{UPLOAD_KEEP} uploads are stored and a running session uses "
                                                     "them all: stop it first"})
                del uploads[old]
                try:
                    os.unlink(os.path.join(UPLOADS, old))
                except OSError:
                    pass
            files.uploads_busy += 1
        tmp = None
        try:
            os.makedirs(UPLOADS, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=UPLOADS, prefix=".part-")
            left = size
            self.connection.settimeout(60)      # a client that goes quiet for a minute is gone
            try:
                with os.fdopen(fd, "wb") as f:
                    while left > 0:
                        b = self.rfile.read(min(left, 1 << 20))
                        if not b:
                            break
                        f.write(b)
                        left -= len(b)
            except (socket.timeout, ConnectionError):
                pass                            # the client is gone: left stays above 0
            finally:
                self.connection.settimeout(None)
            if left:                            # the client went away
                return self._json(400, {"error": "the body ended before Content-Length bytes"})
            uid = os.urandom(16).hex() + "." + ext
            os.rename(tmp, os.path.join(UPLOADS, uid))
            tmp = None
            with uploads_lock:
                uploads[uid] = size
            log(f"upload stored: {size} bytes")
            return self._json(200, {"upload": uid, "bytes": size})
        except OSError as e:
            log("upload failed:", e.strerror or type(e).__name__)
            try:
                return self._json(500, {"error": f"the file could not be stored ({e.strerror or 'error'})"})
            except OSError:
                return None
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            with uploads_lock:
                files.uploads_busy -= 1
