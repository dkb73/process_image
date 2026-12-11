#!/usr/bin/env python3
"""Store people's faces from photo files, through the running service (standard library, and the ffmpeg program).

    python3 enroll_photo.py E1001.jpg E1002.png        the file's name without its ending is the employee ID
    python3 enroll_photo.py photos/                    every .jpg, .jpeg and .png in the folder
    python3 enroll_photo.py --bridge http://127.0.0.1:8765 --largest group.jpg

The pipeline stores a face only from video, so each photo is made into a four-second video of that one picture and
posted to the service (POST /upload). One command then stores the face found in it: "enroll_photo", which names the
upload and the person and no camera. The service plays the video in a slot of the pipeline that no client sees, and
answers with one "photo" event. It keeps the face as it keeps any other: in PostgreSQL when it runs with FP_DB and
FP_FACE_KEY (faces.py), otherwise until the pipeline stops.

A photo is refused when no face is found in it, when it shows more than one face (--largest takes the largest), or
when the face is already known under another name. A person who is stored already gets the new face in place of the
old one.

A session that is running goes on, and gets the face: its cameras are not touched. With none running, the service
starts the pipeline with no cameras for these photos, and stops it when this program ends. The first photo then
waits for the models to load.

Limit: it does not work while the service runs a fixed camera list (FP_CAMERAS), which takes no files.
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

from enroll_photo_parts.client import WS, Gone, Refused, post

ENDINGS = (".jpg", ".jpeg", ".png")
# The picture inside 1280x720, the size of a camera's video, as H.264 without B-frames
TO_VIDEO = ["-t", "4", "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-c:v", "libx264", "-bf", "0", "-g", "15", "-an"]


def enroll(host, port, photo, name, largest, wait_s=120.0, ws=None):
    """Store the face in `photo` for `name`. Returns the label. Refused when it is not stored. `ws` is a connection
    to use and leave open (several photos, one after the other); without it one is opened for this photo."""
    with tempfile.TemporaryDirectory(prefix="fpphoto") as d:
        video = os.path.join(d, "photo.mp4")
        made = subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "15", "-i", photo]
                              + TO_VIDEO + [video], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if made.returncode:
            raise Refused("ffmpeg could not read it: " + made.stdout.decode(errors="replace").strip()[-200:])
        upload = post(host, port, video)
    own = ws is None
    if own:
        ws = WS(host, port)
    try:
        # No camera is named: the service plays the upload in a slot of its own and stores the face it finds there
        ws.send({"op": "enroll_photo", "upload": upload, "name": name, "largest": largest})
        end = time.monotonic() + wait_s             # the pipeline may have to load its models first
        while True:
            m = ws.recv(end)
            if m.get("event") == "error":           # a service from before this command, or one that cannot start
                raise Refused(str(m.get("message"))[:200])
            if m.get("event") == "photo" and m.get("upload") == upload:
                if m.get("state") == "stored":
                    return m["label"]
                raise Refused(str(m.get("detail"))[:200])
    finally:
        if own:
            ws.close()              # which also ends the session the service started for this photo, if it did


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
    failed, ws = 0, None
    for name, photo in todo:        # one connection for all of them: the pipeline is started once at most
        try:
            ws = ws or WS(host, port)
            label = enroll(host, port, photo, name, largest, ws=ws)
            print(f"{name}: stored under label {label}")
        except Refused as e:
            failed += 1
            print(f"{name}: NOT stored: {e}")
            if isinstance(e, Gone):                 # the next photo gets a new connection
                ws.close()
                ws = None
        except OSError as e:
            raise SystemExit(f"the service at {bridge} went away: {type(e).__name__}")
    if ws:
        ws.close()
    print(f"{len(todo) - failed} of {len(todo)} stored")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
