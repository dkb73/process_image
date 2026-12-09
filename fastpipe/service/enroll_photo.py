#!/usr/bin/env python3
"""Store people's faces from photo files, through the running service (standard library, and the ffmpeg program).

    python3 enroll_photo.py E1001.jpg E1002.png        the file's name without its ending is the employee ID
    python3 enroll_photo.py photos/                    every .jpg, .jpeg and .png in the folder
    python3 enroll_photo.py --bridge http://127.0.0.1:8765 --largest group.jpg

The pipeline stores a face only from video, so each photo is made into a four-second video of that one picture,
posted to the service (POST /upload), played as the only camera of a session, and the face found in it is stored with
the same "enroll" command the camera page sends. The service keeps the face as it keeps any other: in PostgreSQL when
it runs with FP_DB and FP_FACE_KEY (faces.py), otherwise until the pipeline stops.

A photo is refused when no face is found in it, when it shows more than one face (--largest takes the largest), or
when the face is already known under another name. A person who is stored already gets the new face in place of the
old one.

Limits: it starts a session of its own, so it does not work while the service runs a fixed camera list (FP_CAMERAS),
and it ends a session somebody else is running. One session per photo: about ten seconds each.
"""
import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse

LABELS = 300                # bridge.py: a face is stored under label 0 to LABELS - 1
ENDINGS = (".jpg", ".jpeg", ".png")
# The picture inside 1280x720, the size of a camera's video, as H.264 without B-frames
TO_VIDEO = ["-t", "4", "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-c:v", "libx264", "-bf", "0", "-g", "15", "-an"]
NO_FACE_S = 8.0             # results for this long and no face in them: the photo has none


class Refused(Exception):
    """This photo is not stored; the text says why."""


class WS:
    """Just enough of a WebSocket client: masked text frames out, text frames in as dicts."""

    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /ws HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.f = self.s.makefile("rb")
        if b"101" not in self.f.readline():
            raise SystemExit("the service refused the WebSocket")
        while self.f.readline().strip():
            pass

    def send(self, obj):
        data = json.dumps(obj).encode()
        n, mask = len(data), os.urandom(4)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    def recv(self, until):
        """The next text message as a dict. Refused when none came by the time `until` (time.monotonic())."""
        while True:
            left = until - time.monotonic()
            if left <= 0:
                raise Refused("the service did not answer in time")
            self.s.settimeout(left)
            try:
                h = self.f.read(2)
                if len(h) < 2:
                    raise Refused("the service closed the connection")
                op, n = h[0] & 0x0F, h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self.f.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self.f.read(8))[0]
                data = self.f.read(n)
            except socket.timeout:
                raise Refused("the service did not answer in time") from None
            if op == 8:
                raise Refused("the service closed the connection")
            if op == 1:
                try:
                    m = json.loads(data)
                except ValueError:
                    continue
                if isinstance(m, dict):
                    return m

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def pick(boxes, largest):
    """The face to store out of one result line's boxes ([x1, y1, x2, y2, track, recognised, label, zone, score])."""
    if not boxes:
        raise Refused("no face found")
    if len(boxes) > 1 and not largest:
        raise Refused(f"{len(boxes)} faces found: use a photo of one person, or --largest")
    return max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))


def label_for(name, names):
    """The label `name` is stored under already, else the lowest one that is free. `names` is label -> name."""
    for label, n in sorted(names.items()):
        if n == name:
            return label
    for label in range(LABELS):
        if label not in names:
            return label
    raise Refused(f"all {LABELS} labels are in use")


def post(host, port, path):
    """POST /upload; the id the service gave the file."""
    with open(path, "rb") as f:
        data = f.read()
    c = http.client.HTTPConnection(host, port, timeout=60)
    try:
        c.request("POST", "/upload", body=data, headers={"X-FP-Upload": "1", "X-FP-Name": "photo.mp4"})
        r = c.getresponse()
        body = r.read()
        if r.status != 200:
            raise Refused(f"the service refused the upload ({r.status}): {body.decode(errors='replace')[:200]}")
        return json.loads(body)["upload"]
    finally:
        c.close()


def enroll(host, port, photo, name, largest, wait_s=60.0, look_s=2.0):
    """Store the face in `photo` for `name`. Returns the label. Refused when it is not stored."""
    with tempfile.TemporaryDirectory(prefix="fpphoto") as d:
        video = os.path.join(d, "photo.mp4")
        made = subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "15", "-i", photo]
                              + TO_VIDEO + [video], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if made.returncode:
            raise Refused("ffmpeg could not read it: " + made.stdout.decode(errors="replace").strip()[-200:])
        upload = post(host, port, video)
    ws = WS(host, port)
    try:
        # "record": False: a photo that is stored is not somebody standing at a camera
        ws.send({"op": "start", "sources": [{"upload": upload, "id": "photo"}], "record": False})
        names, boxes, seen, first = {}, [], None, None
        end = time.monotonic() + wait_s             # the pipeline loads its models first
        # Results for look_s after the first face: recognition answers within a second, and its answer says whether
        # this face is known already.
        while seen is None or time.monotonic() < seen + look_s:
            m = ws.recv(end if seen is None else seen + look_s + 5)
            if m.get("event") == "error":
                raise Refused(str(m.get("message"))[:200])
            if m.get("event") == "stopped":
                raise Refused("the pipeline stopped")
            if m.get("event") == "name":
                if m.get("name"):
                    names[m["label"]] = m["name"]
                else:
                    names.pop(m.get("label"), None)
            elif "event" not in m and "b" in m:
                first = first or time.monotonic()
                if m["b"]:
                    boxes = m["b"]
                    seen = seen or time.monotonic()
                elif seen is None and time.monotonic() > first + NO_FACE_S:
                    raise Refused("no face found")
        face = pick(boxes, largest)
        track, known = face[4], face[6]
        if known >= 0 and names.get(known, name) != name:
            raise Refused(f"this face is already stored under another name (label {known})")
        label = label_for(name, names)
        for _ in range(5):                          # fastpipe stores a face only in a tick that recognised the track
            ws.send({"op": "enroll", "cam": 0, "track": track, "label": label, "name": name})
            end = time.monotonic() + 10
            while True:
                m = ws.recv(end)
                if m.get("event") == "error":
                    raise Refused(str(m.get("message"))[:200])
                if m.get("event") in ("enrolled", "enroll_failed") and m.get("label") == label:
                    break
            if m["event"] == "enrolled":
                return label
            time.sleep(1)
        raise Refused("the pipeline could not store the face (too small, or turned away)")
    finally:
        try:
            ws.send({"op": "stop"})
            ws.recv(time.monotonic() + 5)
        except (Refused, OSError):
            pass
        ws.close()


def photos(paths):
    """[(employee ID, file)] for the files and folders given."""
    out = []
    for p in paths:
        files = sorted(os.path.join(p, f) for f in os.listdir(p)) if os.path.isdir(p) else [p]
        for f in files:
            stem, ending = os.path.splitext(os.path.basename(f))
            if ending.lower() in ENDINGS and stem.strip():
                out.append((stem.strip()[:60], f))
            elif not os.path.isdir(p):
                raise SystemExit(f"{f}: not a .jpg, .jpeg or .png file")
    return out


def main(argv):
    bridge, largest, paths = "http://127.0.0.1:8765", False, []
    it = iter(argv)
    for a in it:
        if a == "--bridge":
            bridge = next(it, "")
        elif a == "--largest":
            largest = True
        elif a.startswith("-"):
            raise SystemExit(__doc__)
        else:
            paths.append(a)
    todo = photos(paths)
    if not todo:
        raise SystemExit(__doc__)
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is not installed: it makes the video the pipeline reads the photo from")
    u = urllib.parse.urlsplit(bridge)
    host, port = u.hostname or "127.0.0.1", u.port or 8765
    try:
        c = http.client.HTTPConnection(host, port, timeout=10)
        c.request("GET", "/config")
        config = json.loads(c.getresponse().read())
        c.request("GET", "/readyz")
        kept = json.loads(c.getresponse().read()).get("faces")
        c.close()
    except (OSError, ValueError) as e:
        raise SystemExit(f"no service at {bridge}: {type(e).__name__}")
    if not config.get("uploads"):
        raise SystemExit("the service runs a fixed camera list (FP_CAMERAS) and takes no files: start it without, "
                         "store the faces, then start it with the list again")
    if kept is None:
        print("the service runs without FP_DB: the faces last until the pipeline stops")
    elif kept.get("state") != "ready":
        print(f"the service's face store is \"{kept.get('state')}\": {kept.get('detail') or 'faces may not be kept'}")
    failed = 0
    for name, photo in todo:
        try:
            label = enroll(host, port, photo, name, largest)
            print(f"{name}: stored under label {label}")
        except Refused as e:
            failed += 1
            print(f"{name}: NOT stored: {e}")
    print(f"{len(todo) - failed} of {len(todo)} stored")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
