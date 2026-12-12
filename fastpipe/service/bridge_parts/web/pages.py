"""GET: the page, the dashboard, the clips, /config, /presence and the two probes. /search/... is in search.py."""
import json
import os
import re
import time
import urllib.parse

from bridge_parts.core.config import CLIPS, HERE, STANDING, T_BOOT, UPLOAD_MAX_MB, VIDEO
from bridge_parts.core.state import presence
from bridge_parts.health.readiness import readiness


class GetRoutes:
    """The part of Handler that answers GET."""

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/ws":
            return self._ws()
        if path == "/healthz":
            return self._json(200, {"status": "ok", "uptime_s": round(time.monotonic() - T_BOOT, 1)})
        if path == "/config":
            return self._json(200, {"video": VIDEO, "uploads": not STANDING, "upload_max_mb": UPLOAD_MAX_MB,
                                    "standing": STANDING})
        if path == "/readyz":
            r = readiness()
            return self._json(200 if r["ready"] else 503, r)
        if path == "/presence":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                since = float(q["since"][0]) if "since" in q else None
                if since is not None and not since == since:
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "since is a number of seconds since 1970 (UTC)"})
            return self._json(200, presence.records(since, q.get("cam", [None])[0], q.get("zone", [None])[0]))
        if path.startswith("/search/"):
            return self._search()
        if path in ("/", "/index.html", "/enroll"):       # /enroll: the same page, with "Add a person" open
            return self._file(os.path.join(HERE, "index.html"), "text/html; charset=utf-8")
        if path == "/dashboard" or path.startswith("/dashboard/"):
            rel = path[len("/dashboard"):].lstrip("/") or "index.html"
            if rel != os.path.basename(rel) or ".." in rel:
                return self.send_error(404)
            dash_dir = os.path.join(HERE, "dashboard")
            full = os.path.realpath(os.path.join(dash_dir, rel))
            if not full.startswith(os.path.realpath(dash_dir) + os.sep) and full != os.path.realpath(dash_dir):
                return self.send_error(404)
            if not os.path.isfile(full):
                return self.send_error(404)
            types = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                     ".js": "text/javascript; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}
            ext = os.path.splitext(rel)[1].lower()
            return self._file(full, types.get(ext, "application/octet-stream"))
        if path == "/clips":
            try:
                names = sorted(n for n in os.listdir(CLIPS) if re.fullmatch(r"[A-Za-z0-9_.-]+\.mp4", n))
            except OSError:
                names = []
            body = json.dumps(names).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        m = re.fullmatch(r"/clip/([A-Za-z0-9_.-]+\.mp4)", path)
        if m:
            return self._file(os.path.join(CLIPS, m.group(1)), "video/mp4")
        self.send_error(404)
