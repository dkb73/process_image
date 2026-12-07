#!/usr/bin/env python3
"""Bridge between the browser test page and the GPU pipeline (runs in WSL next to fastpipe; standard library only).

Browser --WebSocket--> bridge --one pipe per camera--> fastpipe --stdout JSON lines--> bridge --WebSocket--> browser
IP camera --RTSP--> fastpipe (the bridge only passes the address on)

  GET /            the test page (index.html)
  GET /enroll      the same page with "Add a person": several faces of one person, taken while the head turns
  GET /clips       JSON list of test clips on the laptop
  GET /clip/<name> one test clip (byte ranges supported)
  GET /ws          WebSocket
      text   {"op":"start","cams":N,"zoom":0.5} | {"op":"start","sources":[null,"rtsp://...",{"url":"rtsp://...","id":"gate"}]}
             A source is null (frames are pushed), an address, or an object with "id" (optional) and one of "url",
             "clip" (the name of a file in FP_CLIPS: {"clip":"door.mp4"}) or "upload" (an id POST /upload gave:
             {"upload":"<32 hex>.mp4"}). The pipeline plays a clip or an upload as a camera and starts it again at its end.
             "record":false keeps the session out of GET /presence (enroll_photo.py: a photo is not a visit).
             {"op":"camera","cam":i,"url":"rtsp://..."|null,"id":"gate"}      attach or detach a camera while running
                                                          (or "clip":... / "upload":... in place of "url")
             {"op":"zones","cam":i,"zones":[{"id":1,"name":"Door","pts":[[x,y],...]}]}
             {"op":"enroll","cam":i,"track":t,"label":l,"name":"Asha"} | {"op":"stop"}
                                                          "person_name":"Asha Rao" (optional, with FP_DB): the person's
                                                          name in the database, where "name" is the employee ID
                                                          "combine":true (optional): a later face of the same "name",
                                                          sent with another free label, is not kept as a row of its
                                                          own: the person's row becomes the mean of all their faces,
                                                          and "enrolled" then carries "into" (that row) and "combined"
                                                          (how many faces are in it)
             {"op":"forget","label":l}                    the face stored under that label is dropped
             {"op":"video","cam":i,"on":true|false}       take, or stop taking, the video of a camera (see FP_VIDEO)
             {"op":"results","on":true|false}             take, or stop taking, frame-result JSON on this socket
                                                          (default on); reply: {"event":"results","on":true|false}
             {"op":"camera_add","url":"rtsp://...","id":"gate"} | {"op":"camera_remove","cam":i}
                                                          change the camera list (only with FP_CAMERAS_EDIT, below)
      binary [u8 cam][u8 key][u16 0][u32 frame number] + one H.264 access unit (Annex B), for cameras with no address
      back   fastpipe's result and event lines, unchanged (never its "video" lines), plus
             {"event":"log"|"stopped"|"error"|"video"|"session"|"zones_set"|"name"|"cameras_saved",...}
             Every client learns the video mode (FP_VIDEO): "video":"drawn"|"raw" is in fastpipe's "ready" event and in
             the "session" event. The answer to op video is {"event":"video","cam":i,"state":"on"|"off"|"rejected",
             "drawn":true|false,"detail":...}. If fastpipe cannot make the picture for a camera, its subscribers get
             {"event":"video","cam":i,"state":"off","drawn":...,"detail":<why>} and a later "on" for it is rejected.
             binary: about a second of a subscribed camera's video, the file fastpipe wrote ("FPV1" ...), unchanged.
             Byte 5 of the file is the codec: 1 = H.264; with bit 0x80 set (0x81) the boxes, names and zone outlines
             are drawn in the picture (FP_VIDEO=drawn), without it the camera's own video is sent (FP_VIDEO=raw).
             A message that cannot be carried out is answered with {"event":"error","message":...}; the
             connection stays.
  POST /upload     the raw bytes of a video file, which a session can then play as a camera ({"upload":id}). Headers:
                   X-FP-Upload: 1 (required, else 403: a custom header cannot be sent by another site's page without a
                   preflight, which this server does not answer), Content-Length (required, 411; at most FP_UPLOAD_MAX_MB,
                   413), X-FP-Name: the file's own name, used for its extension only (mp4, m4v, mov, mkv, webm, ts, h264,
                   h265; mp4 when the header is absent, 415 for any other). Answer {"upload":"<32 hex>.<ext>","bytes":n}.
                   409 when the service runs a standing session (FP_CAMERAS), or 8 uploads are stored and a running
                   session uses all of them (otherwise the oldest one no session uses is deleted to make room). 400 for
                   an empty body, a bad length or a body that ends early. An upload is deleted when the session that uses
                   it ends, and everything left in <FP_PIPES>/uploads is deleted when the bridge starts.
  POST /people     add a person from a photo: the body is a JPEG or PNG file (at most 10 MB) that shows one face. Headers:
                   X-FP-Upload: 1 (required, as for /upload), Content-Length, X-FP-Employee-Id (1 to 60 characters) and
                   X-FP-Person-Name (1 to 200), both percent-encoded UTF-8. ?largest=1 takes the largest face of several.
                   The bridge makes the photo into a short video (the ffmpeg program), plays it in a session of its own
                   and stores the face found in it (enroll_photo.py), then writes the name to the database.
                   Answer {"employee_id":...,"name":...,"label":n}. 422 with the reason when the photo is not used (no
                   face, several faces, a face already known under another name). 409 when the service runs a standing
                   session (FP_CAMERAS) or a session is running. 503 without a ready face store (FP_DB, FP_FACE_KEY) or
                   without ffmpeg. 400, 403, 411, 413, 415 as for /upload. Needs migration 004 of fastpipe/recorder.
  GET /config      what the page may rely on before it starts a session:
                   {"video":"drawn"|"raw","uploads":true|false,"upload_max_mb":512,"standing":true|false}
                   (uploads is false when the service runs a standing session)
  GET /presence    who is in each camera and zone, one record per second (presence.py has the rules):
                   [{"CamID":"0","ZoneID":"1","Time_stamp":"2026-12-03T10:15:42Z","Users":["Asha"],"Unknown":2},...]
                   ?since=<unix seconds> for every second from then on (default: the newest finished second),
                   ?cam=<CamID> and ?zone=<ZoneID> to filter
  GET /healthz     liveness: 200 while the bridge answers. No GPU call
  GET /readyz      readiness: 200 when a session can run (binary, engines, thresholds, GPU, running session), else 503.
                   The JSON body lists every check. The rules are above readiness() below.

Who gets a session's output:
  Without FP_CAMERAS, a session belongs to the WebSocket that sent start and ends with it. Nobody else sees it.
  With FP_CAMERAS=<file> the bridge runs one standing session by itself, from that file:
      [{"url":"rtsp://...","id":"gate","zones":[{"id":1,"name":"Door","pts":[[x,y],...]}]}, ...]   (id, zones optional)
  fastpipe is started again whenever it exits (run_standing has the timing). Every WebSocket is a viewer: it gets one
  "session" event that describes the session, then events and, by default, every frame result. A viewer may send
  results, zones, enroll, forget and video; start, stop and camera are refused. Viewers come and go without touching the session.
  With FP_CAMERAS_EDIT=1 as well, the file is the bridge's to write: a viewer may add a camera (camera_add) and remove
  one (camera_remove), and the zones a viewer sets are saved too. After each change of the list the bridge writes the
  file and starts fastpipe again from it (the rules are above edit_cameras). The file may then be missing or hold an
  empty list: the bridge waits for the first camera. Addresses are taken and never given back.

Environment: FP_PORT, FP_HOST (address to listen on, default loopback), FP_BIN, FP_ENGINES, FP_REC, FP_CLIPS, FP_PIPES,
FP_MAX_CAMS (camera slots one session may ask for, default 16, at most 64),
FP_VIDEO (drawn, the default: fastpipe draws the boxes, names and zones into the video and encodes it again, for every
camera slot, pushed frames included; raw: the camera's own video as it came, IP cameras only, the page draws the boxes),
FP_UPLOAD_MAX_MB (largest POST /upload body, default 512), FP_START_GRACE_S, FP_STALL_S,
FP_GPU_CACHE_S, FP_GPU_TIMEOUT_S, FP_SELFCHECK, FP_SELFCHECK_TIMEOUT_S,
FP_CAMERAS (the camera list of the standing session), FP_CAMERAS_EDIT (set: clients may change that list and the
bridge writes the file), FP_RESTART_OK_S (see run_standing, default 60),
FP_WATCH_STDIN (set: stop when the bridge's own input closes; wsl_run.sh sets it),
FP_DB and FP_FACE_KEY (keep the faces in PostgreSQL: see "Faces" below).

Faces:
  fastpipe keeps the faces it was given by enroll in GPU memory and loses them when it exits. With
  FP_DB=<PostgreSQL address> and FP_FACE_KEY=<a secret> the bridge keeps them (faces.py, which needs psycopg 3):
  every face fastpipe stores is written to the database with its name and the picture it was made from, and every
  stored face is given back to fastpipe each time it starts, so names outlast a restart of the pipeline, of the
  bridge and of the machine. Without FP_DB nothing changes and nothing but the standard library is needed.
Zone names: after each zone list ("Z <cam> ...") the bridge sends one "ZN <cam> <zone id> <Base64 of the name>" for every
  zone that has a name, because fastpipe forgets a camera's zone names whenever it gets that camera's zone list.
Names: a name given to a face is also sent to fastpipe ("N <label> <Base64 of the name>"; "N <label> -" removes it) so that
  it can write the name beside the face in the drawn video. Names are never written to the log.
Files: a clip or an upload is sent to fastpipe as a path ("C <cam> <path>", the rest of the line). The path stays on the
  server: a client only ever sees {"clip": name} or {"upload": id}, and the path is blanked out of any line fastpipe
  prints. Clips and uploads are for a client's own session: the FP_CAMERAS file and camera_add take rtsp:// cameras only.
The bridge has no login: whoever can reach the port can run the pipeline and read the probes.
A camera address can carry a password: it goes to fastpipe and nowhere else, not to the log and not to a client.
"""
import base64
import hashlib
import json
import math
import os
import queue
import re
import socket
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from presence import Presence

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("FP_PORT", "8765"))
HOST = os.environ.get("FP_HOST", "127.0.0.1")                   # IPv4 address to listen on; 0.0.0.0 inside a container
FASTPIPE = os.environ.get("FP_BIN", "/root/fastpipe/build/fastpipe")
ENGINES = os.environ.get("FP_ENGINES", "/root/fastpipe/engines")
DET = "det_r384_fp16.plan"                                      # detector engine
REC = os.environ.get("FP_REC", "rec_edgeface_s_fp16.plan")      # recogniser engine; its .thr file sets the match threshold
CLIPS = os.environ.get("FP_CLIPS", "/mnt/e/bench")
PIPES = os.path.abspath(os.environ.get("FP_PIPES", "/tmp/fplive"))      # folder for the camera pipes and video pieces
MAX_CAMS = max(1, min(64, int(os.environ.get("FP_MAX_CAMS", "16"))))   # camera slots one session may ask for
VIDEO = os.environ.get("FP_VIDEO", "drawn")                     # drawn: boxes drawn into the video by fastpipe; raw: as it came
if VIDEO not in ("drawn", "raw"):
    raise SystemExit("FP_VIDEO is drawn or raw")
UPLOADS = os.path.join(PIPES, "uploads")                        # files clients posted (POST /upload), mode 0700
UPLOAD_MAX_MB = float(os.environ.get("FP_UPLOAD_MAX_MB", "512"))
if UPLOAD_MAX_MB == int(UPLOAD_MAX_MB):
    UPLOAD_MAX_MB = int(UPLOAD_MAX_MB)
UPLOAD_MAX = int(UPLOAD_MAX_MB * (1 << 20))
PHOTO_MAX = 10 << 20                                            # largest POST /people body
people_lock = threading.Lock()
UPLOAD_KEEP = 8                                                 # stored uploads at most
UPLOAD_EXTS = ("mp4", "m4v", "mov", "mkv", "webm", "ts", "h264", "h265")
UPLOAD_ID = re.compile(r"[0-9a-f]{32}\.(?:" + "|".join(UPLOAD_EXTS) + ")")
CLIP_NAME = re.compile(r"[A-Za-z0-9_.-]+\.mp4")                 # a clip's name, for GET /clip/<name> and {"clip": name}
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# readiness (GET /readyz); the rules are above readiness()
START_GRACE_S = float(os.environ.get("FP_START_GRACE_S", "60"))     # a new session may take this long to report ready
STALL_S = float(os.environ.get("FP_STALL_S", "10"))                 # frames going in this long with no result = stalled
INPUT_GAP_S = 2.0                                                   # frames further apart than this: the input paused
GPU_CACHE_S = float(os.environ.get("FP_GPU_CACHE_S", "10"))         # one nvidia-smi answer is reused this long
GPU_TIMEOUT_S = float(os.environ.get("FP_GPU_TIMEOUT_S", "5"))      # nvidia-smi slower than this counts as no GPU
SELFCHECK = os.environ.get("FP_SELFCHECK", "0") not in ("", "0")    # load the engines once when the bridge starts
SELFCHECK_TIMEOUT_S = float(os.environ.get("FP_SELFCHECK_TIMEOUT_S", "120"))
CAMERAS_FILE = os.environ.get("FP_CAMERAS", "")                     # the camera list of the standing session
STANDING = bool(CAMERAS_FILE)                                       # the bridge runs the session; clients only view it
# clients may add and remove cameras, and the bridge writes the camera list
CAMERAS_EDIT = STANDING and os.environ.get("FP_CAMERAS_EDIT", "0") not in ("", "0")
RESTART_S = (2, 4, 8, 16, 30)                                       # standing session: waits before fastpipe is started
RESTART_OK_S = float(os.environ.get("FP_RESTART_OK_S", "60"))       # again; the rules are above run_standing()
LABELS = 300                                                        # enroll stores a face under label 0 to LABELS - 1
FACES_DB = os.environ.get("FP_DB", "")                              # PostgreSQL address: keep the faces there
FACE_KEY = os.environ.get("FP_FACE_KEY", "")                        # encrypts the stored faces; no key, no storing
MODEL = REC[:-5] if REC.endswith(".plan") else REC                  # the recogniser a stored face belongs to
faces = None                                                        # faces.Faces when FP_DB is set (main)
VIDEO_MAX = 16 << 20                                                # a video piece of this size or more is not sent
# A client with this many messages waiting, or this many bytes, is too slow and is closed. The count is 10 seconds
# of results from every camera slot the bridge allows, at 30 a second, and never less than 2000.
SENDQ_MSGS = max(2000, 300 * MAX_CAMS)
SENDQ_BYTES = 64 << 20
T_BOOT = time.monotonic()
presence = Presence()       # per-second summary of the current session's results, for GET /presence
# Guards what clients are told and what they set: the list of clients, and each session's cameras, zones, names and
# video subscriptions together with the control lines that follow from them (so those reach fastpipe in the order of
# the changes). Held for bookkeeping only, never while something is written to a client or to fastpipe.
hub = threading.RLock()
clients = set()             # every connected WebSocket client


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def no_address(text):
    """`text` with every camera address in it blanked. fastpipe and the libraries under it may name one in an error."""
    return re.sub(r"rtsps?://[^\s\"'<>]+", "rtsp://(address hidden)", text)


VIDEO_MODE = 2 if VIDEO == "drawn" else 1       # the mode of "V <cam> <mode>": 2 boxes drawn in, 1 the camera's own video


def combine(rows):
    """One gallery row for several faces of one person: the mean of their embeddings, at length 1 again, so that
    one dot product with it is the cosine similarity to the person. `rows` are gallery rows (512 half floats)."""
    total = [0.0] * 512
    for row in rows:
        for i, v in enumerate(struct.unpack("<512e", row)):
            if math.isfinite(v):
                total[i] += v
    norm = math.sqrt(sum(v * v for v in total))
    if not norm:
        return rows[0]
    return struct.pack("<512e", *(v / norm for v in total))


def name_line(label, name):
    """The control line that gives fastpipe the name to write beside a face. Never logged."""
    return f"N {label} {base64.b64encode(name.encode()).decode()}"


def video_event(cam, state, detail=None):
    m = {"event": "video", "cam": cam, "state": state, "drawn": VIDEO == "drawn"}
    if detail is not None:
        m["detail"] = detail
    return json.dumps(m)


def camera_url(u):
    """A network camera address fit to hand to the pipeline, or ValueError. Only rtsp:// and rtsps://, and no blanks
    or control characters: the address travels to fastpipe on one control line."""
    if not isinstance(u, str) or not re.fullmatch(r"rtsps?://[\x21-\x7e]{1,480}", u):
        raise ValueError("a camera address must look like rtsp://user:password@host:554/path, with no blanks")
    return u


# Files as cameras. A client names a clip or an upload; the path stays here (fastpipe gets it, nobody else).
uploads_lock = threading.Lock()     # guards the four below; taken before session_lock, never after it
uploads = {}                        # id -> size of each stored upload, oldest first
uploads_busy = 0                    # bodies being received now (they count towards UPLOAD_KEEP)
uploads_claimed = {}                # id -> how many commands have resolved it and not yet handed it to a session
CTRL = re.compile(r"[\x00-\x1f\x7f]")


def file_in(root, name, what):
    """The real path of the plain file `name` in the folder `root`, or ValueError (which never shows a path)."""
    real, base = os.path.realpath(os.path.join(root, name)), os.path.realpath(root)
    try:
        ok = real != base and os.path.commonpath([real, base]) == base and stat.S_ISREG(os.stat(real).st_mode)
    except (OSError, ValueError):
        ok = False
    if not ok:
        raise ValueError(f"no such {what}")
    if CTRL.search(real) or "://" in real:
        raise ValueError(f"this {what} cannot be handed to the pipeline (its path has control characters or ://)")
    return real


def clip_path(name):
    if not isinstance(name, str) or not CLIP_NAME.fullmatch(name):
        raise ValueError('a clip is the name of a file in the clips folder, like {"clip":"door.mp4"}')
    return file_in(CLIPS, name, "clip")


def upload_path(uid):
    if not isinstance(uid, str) or not UPLOAD_ID.fullmatch(uid):
        raise ValueError('an upload is the id POST /upload gave, like {"upload":"<32 hex>.mp4"}')
    return file_in(UPLOADS, uid, "upload")


def uploads_in_use():
    """Ids of the uploads the running session plays, or that a command has resolved for one. The caller holds
    uploads_lock."""
    s = current()
    used = {f["upload"] for f in s.files if f and "upload" in f} if s else set()
    return used | set(uploads_claimed)


def unclaim(ids):
    with uploads_lock:
        for u in ids:
            uploads_claimed[u] = uploads_claimed.get(u, 1) - 1
            if uploads_claimed[u] <= 0:
                del uploads_claimed[u]


def drop_uploads(ids):
    """Delete these uploads, unless a session plays them or a command is about to hand them to one."""
    with uploads_lock:
        used = uploads_in_use()
        for u in ids:
            if u in used:
                continue
            uploads.pop(u, None)
            try:
                os.unlink(os.path.join(UPLOADS, u))
            except OSError:
                pass


def camera_source(s, claims=None):
    """One entry of start's "sources": None (frames are pushed), an address, or an object with "id" and one of "url",
    "clip", "upload". Returns None, or {"url": what fastpipe is given after "C <cam> " (an address or a real path),
    "id": ..., "file": None | {"clip": name} | {"upload": id}}. An upload that is resolved is added to `claims` (and
    protected from deletion until unclaim)."""
    if s is None:
        return None
    if isinstance(s, dict):
        cid = s.get("id")
        if cid is not None and not (isinstance(cid, str) and re.fullmatch(r"[\x20-\x7e]{1,64}", cid)):
            raise ValueError("a camera id is 1 to 64 plain characters")
        kinds = [k for k in ("url", "clip", "upload") if s.get(k) is not None]
        if len(kinds) > 1:
            raise ValueError('a camera takes one of "url", "clip" and "upload"')
        if not kinds:
            return None if cid is None else {"url": None, "id": cid, "file": None}
        if kinds[0] == "clip":
            return {"url": clip_path(s["clip"]), "id": cid, "file": {"clip": s["clip"]}}
        if kinds[0] == "upload":
            with uploads_lock:      # resolved and claimed in one step, so that nothing deletes it in between
                path = upload_path(s["upload"])
                if claims is not None:
                    uploads_claimed[s["upload"]] = uploads_claimed.get(s["upload"], 0) + 1
                    claims.append(s["upload"])
            return {"url": path, "id": cid, "file": {"upload": s["upload"]}}
        return {"url": camera_url(s["url"]), "id": cid, "file": None}
    return {"url": camera_url(s), "id": None, "file": None}


def fastpipe_args(pipes, cams, zoom):
    """The command line of one live run that reads `cams` camera pipes in the folder `pipes`."""
    return [FASTPIPE,
            "--det", f"{ENGINES}/{DET}", "--rec", f"{ENGINES}/{REC}",
            "--live", f"{pipes}/cam{{r}}.h264", "--live-size", "1280x720", "--live-fps", "30",
            "--counts", str(cams), "--analyze-fps", "10",
            # two cameras never fill a batch: launch a tick as soon as a frame is ready
            "--min-batch", "1", "--max-wait-ms", "0",
            # the GPU is nearly idle here, so re-check names every second (enrolment shows up fast)
            "--recheck-s", "1",
            # close-up cameras: shrink the picture for the detector (it misses faces that fill the frame)
            "--det-zoom", f"{zoom:.2f}",
            # where the video pieces of network cameras go (off until a client asks for a camera's video)
            "--live-video", pipes,
            "--out", f"{pipes}/out", "--tag", "live"]


class Session:
    """One run of fastpipe and its camera pipes. Only one exists at a time (one GPU). It belongs to the client that
    started it, or to nobody: that is the standing session (FP_CAMERAS), which every client watches and which gets a
    new Session each time fastpipe is started again."""

    def __init__(self, cams, owner, zoom=1.0, sources=None, prev=None, fresh=True, record=True):
        self.cams = cams
        self.record = record        # False (start's "record": false): nothing of it reaches GET /presence, and
                                    # /readyz does not list its cameras. A photo that is stored is not a visit
        self.owner = owner          # the Client that started it and gets its output; None: every client gets it
        self.zoom = zoom
        self.sources = sources
        # per camera slot: its network address (None = frames are pushed over the WebSocket), the id to report it
        # under, and the last state fastpipe reported for a network camera
        self.urls = [None] * cams       # an rtsp:// address or, for a clip or an upload, its real path (never shown)
        self.files = [None] * cams      # for those: {"clip": name} or {"upload": id}, which is what clients may see
        self.video_failed = {}          # camera slot -> why fastpipe cannot draw its video
        self.ids = [str(i) for i in range(cams)]
        self.net = [None] * cams
        self.t_net = None           # since when at least one network camera has been online
        for i, s in enumerate(sources or []):
            if s:
                self.urls[i] = s["url"]
                self.files[i] = s.get("file")
                self.ids[i] = s["id"] or str(i)
        # what clients set. A run of the standing session takes the zones and the video subscriptions over from the
        # run before it (`prev`); the names go, because fastpipe has forgotten the faces they were given to.
        self.zones = prev.zones if prev else {}     # camera slot -> its zones as last set (zone_defs)
        self.video = prev.video if prev else {}     # camera slot -> the clients that take its video
        self.names = {}                             # label -> the name given with an enroll that succeeded
        self.enrolling = {}                         # (cam, track, label) -> name: fastpipe has not answered yet
        self.combining = set()                      # those of them whose face joins the person's other faces
        self.combined = {}                          # name -> {"label", "rows", "pic"}: the faces behind one gallery row
        self.restarts = prev.restarts + 1 if prev else 0
        self.t_next = None          # standing session: fastpipe is down until then (monotonic), because of `why`
        self.why = ""
        if prev is None and fresh and record:
            presence.reset()        # a new session: its seconds start empty
            for i, cid in enumerate(self.ids):
                presence.set_camera(i, cid)
        self.alive = False          # fastpipe runs and was not told to stop
        self.gone = False           # another session took this one's place (the camera list was changed): whatever
                                    # this fastpipe still prints is about cameras the slots no longer mean
        self.quit = False           # stop() was called
        self.ready = False
        self.proc = None
        self.done = threading.Event()       # fastpipe has exited and its last line has been dealt with
        self.ctl = queue.Queue()            # control lines on their way to fastpipe
        self.bad_pieces = 0
        # for GET /readyz (monotonic seconds)
        self.t_start = time.monotonic()
        self.t_in = 0.0             # last frame handed to fastpipe
        self.t_wait = None          # first frame of the current run of input that no result has followed yet
        self.t_first = None         # first result line from fastpipe
        self.t_out = None           # last result line from fastpipe
        self.frames_in = 0
        self.results_out = 0
        self.queues = [queue.Queue() for _ in range(cams)]
        self.paths = []

    def launch(self):
        """Make the camera pipes and start fastpipe. OSError when that cannot be done."""
        os.makedirs(PIPES, exist_ok=True)
        for name in os.listdir(PIPES):          # video pieces that a run which crashed left behind
            if re.fullmatch(r"cam\d+\.d?\d+\.fpv(\.tmp)?", name):
                try:
                    os.unlink(f"{PIPES}/{name}")
                except OSError:
                    pass
        for i in range(self.cams):
            p = f"{PIPES}/cam{i}.h264"
            if os.path.exists(p):
                os.unlink(p)
            os.mkfifo(p)
            self.paths.append(p)
        args = fastpipe_args(PIPES, self.cams, self.zoom)
        log("starting", " ".join(args))
        self.t_start = time.monotonic()
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     cwd=os.path.dirname(os.path.dirname(FASTPIPE)))
        self.alive = True
        threading.Thread(target=self._stdout, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()
        threading.Thread(target=self._control, daemon=True).start()

    def send(self, text, *, frame_result=False):
        """One text message to whoever watches this session: the client that owns it, or every client."""
        with hub:
            for c in (self.owner,) if self.owner else clients:
                if not frame_result or c.wants_results:
                    c.send(text)

    def _stdout(self):
        try:
            for raw in self.proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._line(line)
        except Exception as e:      # a reader that stops leaves fastpipe stuck on its output: end the run instead
            log("reading fastpipe's output failed:", type(e).__name__, no_address(str(e)))
            self.proc.kill()
        code = self.proc.wait()
        log("fastpipe exited", code)
        with hub:
            was_alive, self.alive = self.alive, False
        self.ctl.put(None)
        if was_alive and self.owner:        # the standing session's viewers are told by run_standing
            self.send(json.dumps({"event": "stopped", "code": code}))
        self.done.set()

    def _line(self, line):
        """One line of fastpipe's output."""
        if self.gone:
            return
        if line.startswith('{"cam"'):       # a result line: the pipeline is answering
            now = time.monotonic()
            if self.t_first is None:
                self.t_first = now
            self.t_out = now
            self.results_out += 1
            self.t_wait = None
            if self.record:
                presence.feed(line, time.time())
            return self.send(line, frame_result=True)
        if line.startswith('{"event":"video"'):
            return self._video_piece(line)      # never passed on: the line holds a path on this machine
        if line.startswith('{"event":"video_failed"'):
            return self._video_failed(line)     # not passed on: the subscribers get a video event of ours
        if "rtsp" in line:
            line = no_address(line)
        line = self.scrub(line)
        note = name = None
        # In one step with the send: a client that connects just now learns of this line from its session event or
        # from the line itself, never from neither.
        with hub:
            if not self.ready and line.startswith('{"event":"ready"'):
                # fastpipe has opened its ends of the pipes: connect ours, then tell the browser to start sending
                for i in range(self.cams):
                    threading.Thread(target=self._writer, args=(i,), daemon=True).start()
                self.ready = True
                try:        # every client learns whether the video is drawn by fastpipe or the camera's own
                    line = json.dumps(dict(json.loads(line), video=VIDEO), separators=(",", ":"))
                except ValueError:
                    pass
                self._apply()
            elif line.startswith('{"event":"camera"'):
                note = self._camera_event(line)
            elif line.startswith('{"event":"enroll'):
                name, line = self._enrolled(line)
            if line:
                self.send(line)
            if name and not self.owner:     # every viewer shows the same name
                self.send(name)
        if note:
            log(note)

    def _apply(self):
        """fastpipe is ready: give it what this session has by now. The network cameras, then the zones, then the
        video relays that have a subscriber. The caller holds hub."""
        for i, u in enumerate(self.urls):
            if u:
                self.control(f"C {i} {u}")
        for cam, zones in sorted(self.zones.items()):
            if zones:
                self.zone_controls(cam, zones)
        for cam, subs in sorted(self.video.items()):
            if subs:
                self.control(f"V {cam} {VIDEO_MODE}")
        for label, name in sorted(self.names.items()):
            self.control(name_line(label, name))
        self.load_faces()

    def load_faces(self):
        """Give fastpipe every stored face, and the clients their names. Runs when fastpipe is ready, and once
        more if the database answers only after that. The caller holds hub."""
        if faces is None:
            return
        for label, name, row in faces.rows():
            self.control(f"G {label} {base64.b64encode(row).decode()}")
            self.control(name_line(label, name))
            self.names[label] = name
            presence.set_name(label, name)
            self.send(json.dumps({"event": "name", "label": label, "name": name}))

    def _stderr(self):
        for raw in self.proc.stderr:
            line = self.scrub(no_address(raw.decode("utf-8", "replace").rstrip()))
            if line:
                log("[fastpipe]", line)
                if not self.gone:
                    self.send(json.dumps({"event": "log", "line": line[:300]}))

    def scrub(self, text):
        """`text` with the server paths of this session's files (and their folders) blanked: fastpipe may name one."""
        for p in sorted({u for u in self.urls if u and "://" not in u}, key=len, reverse=True):
            text = text.replace(p, "(file)")
        if "/" in text:
            for d in (UPLOADS, os.path.realpath(UPLOADS), CLIPS, os.path.realpath(CLIPS)):
                text = text.replace(d, "(folder)")
        return text

    def zone_controls(self, cam, zones):
        """The control lines for the zones of one camera: its Z line, then a ZN line for each zone that has a name
        (fastpipe forgets the names when it gets a Z line). The caller holds hub."""
        self.control(zones_line({"cam": cam, "zones": zones}))
        for z in zones:
            if z.get("name"):
                self.control(f"ZN {cam} {z['id']} {base64.b64encode(z['name'].encode()).decode()}")

    def _video_failed(self, line):
        """fastpipe cannot make the drawn video of a camera and will not try again: end that camera's subscriptions."""
        try:
            m = json.loads(line)
            cam = m["cam"]
            if type(cam) is not int or not 0 <= cam < self.cams:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return
        detail = (self.scrub(no_address(str(m.get("detail") or "")))[:200]
                  or "the video of this camera could not be made")
        with hub:
            self.video_failed[cam] = detail
            gone = self.video.pop(cam, ())
            for c in gone:
                c.send(video_event(cam, "off", detail))
        log(f"video of camera {cam} failed: {detail}")

    def _camera_event(self, line):
        """fastpipe says a network camera is connecting, online or offline. Returns a line for the log."""
        try:
            m = json.loads(line)
            i = int(m["cam"])
        except (ValueError, KeyError, TypeError):
            return None
        if not 0 <= i < self.cams:
            return None
        self.net[i] = {k: m.get(k) for k in ("state", "w", "h", "fps", "codec", "detail")}
        self._net_clock()
        return f"camera {i} {m.get('state')} {m.get('detail') or ''}".rstrip()

    def _net_clock(self):
        online = any(c and c["state"] == "online" for c in self.net)
        if not online:
            self.t_net = None
        elif self.t_net is None:
            self.t_net = time.monotonic()

    def _enrolled(self, line):
        """fastpipe stored a face, or gave up on it. The name that came with the request counts from now on, or is
        dropped, and a stored face is kept in the database when there is one. Returns the name event for the
        viewers, if there is a name, and the line to pass on: fastpipe's without the face itself ("emb", "img"),
        which goes to the database and to nobody else. The caller holds hub."""
        try:
            m = json.loads(line)
            key = (int(m["cam"]), int(m["track"]), int(m["label"]))
        except (ValueError, KeyError, TypeError):
            return None, None       # not passed on as it is: it may hold a face
        emb, img = m.pop("emb", None), m.pop("img", None)
        w, h = m.pop("img_w", 0), m.pop("img_h", 0)
        line = json.dumps(m, separators=(",", ":"))
        name = self.enrolling.pop(key, None)
        join = key in self.combining
        self.combining.discard(key)
        if m.get("event") != "enrolled":
            return None, line
        presence.drop(key[2], False)        # a row that was forgotten holds somebody again
        if not name:
            return None, line
        if join:
            try:
                row = base64.b64decode(emb, validate=True)
                rgb = base64.b64decode(img, validate=True) if img and type(w) is int and type(h) is int else None
            except (ValueError, TypeError):
                row = rgb = None
            c = self.combined.get(name)
            if row and len(row) == 1024 and c and c["label"] != key[2]:
                # One more face of a person who has a row: the row becomes the mean of all of them, and the row
                # fastpipe just wrote was only the way to get this face's embedding out of it.
                c["rows"] = (c["rows"] + [row])[-32:]
                mean = combine(c["rows"])
                self.control(f"G {c['label']} {base64.b64encode(mean).decode()}")
                self.control(f"G {key[2]} -")
                presence.drop(key[2])       # the track carries the emptied row until its next check: no name
                if faces is not None:
                    faces.save(c["label"], name, mean, *c["pic"])
                m["into"], m["combined"] = c["label"], len(c["rows"])
                return None, json.dumps(m, separators=(",", ":"))
            if row and len(row) == 1024:
                self.combined[name] = {"label": key[2], "rows": [row], "pic": (rgb, w, h)}
        self.names[key[2]] = name
        self.control(name_line(key[2], name))
        presence.set_name(key[2], name)     # the name GET /presence reports for this person
        if faces is not None:
            try:
                row = base64.b64decode(emb, validate=True)
                rgb = base64.b64decode(img, validate=True) if img and type(w) is int and type(h) is int else None
            except (ValueError, TypeError):
                row = rgb = None
            if not row:
                log("this fastpipe does not report the face it stored: the face is not kept. Build fastpipe again")
            elif not faces.save(key[2], name, row, rgb, w, h):
                log(f"the face for label {key[2]} is not kept: {faces.status()['detail'] or 'not a gallery row'}")
        return json.dumps({"event": "name", "label": key[2], "name": name}), line

    def _video_piece(self, line):
        """fastpipe wrote about a second of a camera's video to a file. Its bytes go to the clients that take that
        camera's video, unchanged, as one binary message each, and the file is deleted. Only a plain file whose real
        path is inside PIPES is read or deleted."""
        try:
            m = json.loads(line)
            cam, path = m["cam"], m["file"]
            if type(cam) is not int or not isinstance(path, str):
                raise ValueError("not a video line")
            real, root = os.path.realpath(path), os.path.realpath(PIPES)
            if real == root or os.path.commonpath([real, root]) != root:
                raise ValueError("the file is outside the pipes folder")
            with hub:
                wanted = bool(self.video.get(cam))
            data = None
            # opened without waiting, so that a name which turns out to be a pipe cannot hold the reader up
            with os.fdopen(os.open(real, os.O_RDONLY | os.O_NONBLOCK), "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError("not a plain file")
                if wanted and st.st_size < VIDEO_MAX:
                    data = f.read(VIDEO_MAX)
            os.unlink(real)
            if st.st_size >= VIDEO_MAX:
                raise ValueError(f"{st.st_size} bytes is too large to send")
        except FileNotFoundError:
            return                  # fastpipe removes a piece that nobody took for a few seconds
        except (ValueError, KeyError, TypeError, OSError) as e:
            self.bad_pieces += 1
            if self.bad_pieces <= 5:
                log("video piece ignored:", e)
            return
        if data is not None and len(data) < VIDEO_MAX:
            with hub:       # so that no piece is queued for a client after the answer that ended its subscription
                for c in self.video.get(cam, ()):
                    c.send_binary(data)

    def camera(self, i, url, cam_id=None, file=None):
        """Attach a network camera (or a file: `url` is its path, `file` what clients may see of it) to slot i, or
        detach it (url None): the slot takes pushed frames again. Either way the slot's video subscriptions end,
        because the camera they were for is gone. Returns the file the slot played before."""
        if not 0 <= i < self.cams:
            raise ValueError(f"this session has camera slots 0 to {self.cams - 1}")
        with hub:
            before = self.files[i]
            self.urls[i], self.files[i] = url, file
            self.video_failed.pop(i, None)
            if cam_id:
                self.ids[i] = cam_id
                presence.set_camera(i, cam_id)
            if url is None:
                self.net[i] = None
                self._net_clock()
            gone = self.video.pop(i, ())
            if self.ready:          # before that, the ready handler sends every address
                if gone:
                    self.control(f"V {i} 0")
                self.control(f"C {i} {url or '-'}")
            for c in gone:
                c.send(video_event(i, "off", "the camera in this slot was changed"))
        return before

    def set_zones(self, cam, zones):
        """Replace the zones of camera slot `cam` with these (from zone_defs). The viewers of the standing session
        are sent the definition, so every page can draw the same zones. The caller holds hub."""
        self.zones[cam] = zones
        presence.set_zones(cam, zones)
        if self.ready:              # before that, the ready handler sends them
            self.zone_controls(cam, zones)
        if not self.owner:
            self.send(json.dumps({"event": "zones_set", "cam": cam, "zones": zones}))

    def enroll(self, cam, track, label, name, join=False):
        """Ask fastpipe to store the face of a track under `label`. The name is kept until fastpipe answers: it
        counts only if the face was stored (_enrolled). The caller holds hub."""
        if name:
            self.enrolling[(cam, track, label)] = name
            if join:
                self.combining.add((cam, track, label))
            while len(self.enrolling) > 256:        # requests fastpipe never answered
                del self.enrolling[next(iter(self.enrolling))]
        self.control(f"E {cam} {track} {label}")

    def forget(self, label):
        """Drop the face stored under `label`: from fastpipe (a track that carries the name loses it at its next
        check, within a few seconds), from the names, and from the database. The caller holds hub."""
        if self.alive and self.ready:
            self.control(f"G {label} -")
            self.control(f"N {label} -")
        self.names.pop(label, None)
        self.combined = {n: c for n, c in self.combined.items() if c["label"] != label}
        presence.drop(label)                # a track may carry the label a little longer: a face with no name
        if faces is not None:
            faces.forget(label)
        self.send(json.dumps({"event": "name", "label": label, "name": None}))

    def set_video(self, client, cam, on):
        """Add a client to those that take the video of camera slot `cam`, or take it out. fastpipe relays a camera's
        video while somebody takes it. The caller holds hub."""
        subs = self.video.setdefault(cam, set())
        had = bool(subs)
        if on:
            subs.add(client)
        else:
            subs.discard(client)
        if bool(subs) != had and self.ready:        # before that, the ready handler turns the relays on
            self.control(f"V {cam} {VIDEO_MODE if subs else 0}")

    def _writer(self, i):
        try:
            with open(self.paths[i], "wb", buffering=0) as f:
                while self.alive:
                    try:
                        seq, data = self.queues[i].get(timeout=0.5)
                    except queue.Empty:
                        continue
                    f.write(b"FPAU" + struct.pack("<IQ", len(data), seq) + data)
        except OSError as e:
            if self.alive:
                log("camera pipe", i, "closed:", e)

    def frame(self, cam, seq, data):
        if self.ready and 0 <= cam < self.cams and self.urls[cam] is None:
            now = time.monotonic()
            if self.t_wait is None or now - self.t_in > INPUT_GAP_S:
                self.t_wait = now       # first frame since the last result, or the input resumed after a pause
            self.t_in = now
            self.frames_in += 1
            self.queues[cam].put((seq, data))

    def control(self, line):
        """Queue one control line for fastpipe. Never waits."""
        if self.alive:
            self.ctl.put((line + "\n").encode())

    def _control(self):
        """Writes the queued control lines to fastpipe. On a thread of its own: a write waits when fastpipe is busy,
        and neither the thread that reads fastpipe's output nor anyone holding hub may wait with it."""
        try:
            while True:
                item = self.ctl.get()
                if item is None:            # stop() or the end of fastpipe
                    break
                if isinstance(item, threading.Event):
                    item.set()              # settle() waits for this
                    continue
                self.proc.stdin.write(item)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass

    def settle(self):
        """Wait, 10 s at most, until the control lines queued so far are written. A client's next command is read
        only after this, so no client can queue lines faster than fastpipe takes them."""
        mark = threading.Event()
        self.ctl.put(mark)
        t0 = time.monotonic()
        while self.alive and not mark.wait(0.2) and time.monotonic() - t0 < 10:
            pass

    def stop(self):
        self.quit = True
        if not self.alive:
            return
        self.control("Q")
        self.alive = False
        self.ctl.put(None)          # fastpipe's input is closed once the Q is written
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        log("session stopped")


session = None
session_lock = threading.Lock()


def current():
    with session_lock:
        return session


def stop_session(reason=None, new=None, by=None):
    """Stop the session, and put `new` in its place if one is given. The client that owned it is told `reason`,
    unless it is `by`, the client that asked for this."""
    global session
    with session_lock:
        s, session = session, new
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


def check_cameras(cams):
    """The entries of a camera list, checked: [{"url": ..., "id": ... or None, "zones": [...]}, ...]. ValueError
    names the entry and says why, and never shows an address."""
    out, ids = [], set()
    for i, c in enumerate(cams):
        try:
            if isinstance(c, dict) and (c.get("clip") is not None or c.get("upload") is not None):
                raise ValueError("a camera list takes rtsp:// cameras only; a clip or an upload is for a client's own session")
            if not isinstance(c, dict) or not isinstance(c.get("url"), str):
                raise ValueError('an entry looks like {"url": "rtsp://...", "id": "gate", "zones": [...]}')
            src = camera_source({"url": c["url"], "id": c.get("id")})
            src["zones"] = zone_defs(c["zones"]) if c.get("zones") is not None else []
            if (src["id"] or str(i)) in ids:
                raise ValueError(f"the id {src['id'] or str(i)!r} is used by another camera (a camera with no id "
                                 "has its place in the list as id)")
        except ValueError as e:
            raise ValueError(f"camera {i}: {e}") from None
        ids.add(src["id"] or str(i))
        out.append(src)
    return out


def load_cameras(path):
    """The camera list of FP_CAMERAS, checked (check_cameras). A list that cannot be used ends the bridge with a
    message that says which entry and why, and never shows an address. With FP_CAMERAS_EDIT the list may be empty
    and the file may be missing: cameras are then added by a client, and the bridge writes the file."""
    least = 0 if CAMERAS_EDIT else 1
    try:
        with open(path, "rb") as f:
            cams = json.loads(f.read().decode("utf-8"))
    except FileNotFoundError as e:
        if CAMERAS_EDIT:
            return []
        raise SystemExit(f"FP_CAMERAS: cannot read {path}: {e.strerror}")
    except OSError as e:
        raise SystemExit(f"FP_CAMERAS: cannot read {path}: {e.strerror}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"FP_CAMERAS: {path} is not JSON (line {e.lineno}, column {e.colno}: {e.msg})")
    except (ValueError, RecursionError):
        raise SystemExit(f"FP_CAMERAS: {path} is not JSON in UTF-8")
    if not isinstance(cams, list) or not least <= len(cams) <= MAX_CAMS:
        raise SystemExit(f"FP_CAMERAS: {path} must hold a list of {least} to {MAX_CAMS} cameras "
                         "(FP_MAX_CAMS sets the limit)")
    try:
        return check_cameras(cams)
    except ValueError as e:
        raise SystemExit(f"FP_CAMERAS: {e}")


def save_cameras(path, cameras):
    """Write a camera list (as check_cameras returns it) to the file FP_CAMERAS names: one camera per line, in the
    form load_cameras reads. The new file takes the place of the old one in one step, so a reader never sees half of
    it; where the folder cannot take a second file (a single file mounted into a container), the file is rewritten
    in place. A new file is readable by its owner only, because addresses can carry passwords; an existing file keeps
    its permissions. OSError when it cannot be written."""
    rows = []
    for c in cameras:
        row = {"url": c["url"]}
        if c["id"]:
            row["id"] = c["id"]
        if c["zones"]:
            row["zones"] = c["zones"]
        rows.append(" " + json.dumps(row))
    data = ("[\n" + ",\n".join(rows) + "\n]\n" if rows else "[]\n").encode()
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC

    def write(to):
        fd = os.open(to, flags, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    tmp = path + ".tmp"
    try:
        write(tmp)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        write(path)


def camera_list(s):
    """The camera list as the standing session `s` holds it now, zones as last set. The caller holds hub."""
    return [{"url": s.urls[i], "id": s.sources[i]["id"], "zones": s.zones.get(i, [])} for i in range(s.cams)]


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
    global session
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
                session = new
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
    global session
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
                mine = session is s
            if mine:
                presence.finish_open()  # the last seconds of this run keep the names they were seen under
                for label in s.names:
                    presence.set_name(label, None)
                nxt = Session(s.cams, None, s.zoom, s.sources, prev=s)
                nxt.t_next, nxt.why = time.monotonic() + wait, why
                with session_lock:
                    mine = session is s
                    if mine:
                        session = nxt
            if mine:
                nxt.send(json.dumps({"event": "stopped", "code": code, "restart_s": wait,
                                     "reason": f"The pipeline stopped ({why}). It is started again in {wait} s."}))
                nxt.send(session_event(nxt))
        if not mine:                    # the camera list was changed, or the bridge shuts down: look again
            step = 0
            continue
        log(f"{why}; starting it again in {wait} s (restart {nxt.restarts})")
        standing_wake.wait(wait)


# ------------------------------------------------------------------------------------------------------ health probes
class GpuProbe:
    """Is a GPU visible? Asks nvidia-smi on its own thread, so a request never waits longer than the timeout, and
    a nvidia-smi that hangs for good leaves one stuck process behind, not one per probe."""

    def __init__(self):
        self.cv = threading.Condition()
        self.result = None          # (ok, detail) of the last check
        self.t = 0.0                # when that check answered
        self.busy = False           # a check is running, or its nvidia-smi has not gone away yet
        self.answered = True        # the running check has stored its result

    def get(self):
        with self.cv:
            if self.result is None or time.monotonic() - self.t >= GPU_CACHE_S:
                if not self.busy:
                    self.busy = True
                    self.answered = False
                    threading.Thread(target=self._run, daemon=True).start()
                if not self.cv.wait_for(lambda: self.answered, GPU_TIMEOUT_S + 2):
                    return {"ok": False, "detail": "the GPU check did not finish", "age_s": 0.0}
            ok, detail = self.result
            return {"ok": ok, "detail": detail, "age_s": round(time.monotonic() - self.t, 1)}

    def _answer(self, ok, detail):
        with self.cv:
            self.result = (ok, detail)
            self.t = time.monotonic()
            self.answered = True
            self.cv.notify_all()

    def _run(self):
        proc = None
        try:
            proc = subprocess.Popen(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            out = proc.communicate(timeout=GPU_TIMEOUT_S)[0].decode("utf-8", "replace").strip()
            first = out.splitlines()[0].strip()[:120] if out else ""
            if proc.returncode == 0 and first:
                self._answer(True, first)
            else:
                self._answer(False, first or f"nvidia-smi exited with code {proc.returncode} and listed no GPU")
        except FileNotFoundError:
            self._answer(False, "nvidia-smi not found")
        except subprocess.TimeoutExpired:
            self._answer(False, f"nvidia-smi gave no answer in {GPU_TIMEOUT_S:g} s")
            proc.kill()
            proc.wait()             # may never return if the driver holds the process; busy then stays set
            proc.stdout.close()
        except Exception as e:      # the check must always answer, or probes would wait for nothing
            self._answer(False, f"nvidia-smi: {e}")
        finally:
            with self.cv:
                self.busy = False


gpu_probe = GpuProbe()
selfcheck = {"state": "running" if SELFCHECK else "off",
             "detail": "loading the engines once" if SELFCHECK else "not asked for (FP_SELFCHECK=1 turns it on)"}
selfcheck_done = threading.Event()


def run_selfcheck():
    """FP_SELFCHECK=1: start fastpipe once, exactly as a one-camera session does, with a camera pipe nobody writes to.
    It must report ready, which shows that both engines load on this GPU and TensorRT version. Then it is stopped."""
    def done(ok, detail):
        selfcheck.update(state="passed" if ok else "failed", detail=detail)
        log("self-check", selfcheck["state"] + ":", detail)
        selfcheck_done.set()

    d = f"{PIPES}/selfcheck"
    t0 = time.monotonic()
    try:
        os.makedirs(d, exist_ok=True)
        p = f"{d}/cam0.h264"
        if os.path.exists(p):
            os.unlink(p)
        os.mkfifo(p)
        proc = subprocess.Popen(fastpipe_args(d, 1, 1.0), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=os.path.dirname(os.path.dirname(FASTPIPE)))
    except OSError as e:
        return done(False, f"could not start fastpipe: {e}")
    ready = threading.Event()
    last = [""]

    def out():
        for raw in proc.stdout:
            if raw.startswith(b'{"event":"ready"'):
                ready.set()

    def err():
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                last[0] = line[:200]
                log("[self-check]", line)

    threading.Thread(target=out, daemon=True).start()
    threading.Thread(target=err, daemon=True).start()
    while not ready.is_set() and proc.poll() is None and time.monotonic() - t0 < SELFCHECK_TIMEOUT_S:
        ready.wait(0.1)
    took = time.monotonic() - t0
    if not ready.is_set() and proc.poll() is None:
        proc.kill()
        proc.wait()
        return done(False, f"fastpipe was not ready after {took:.0f} s; last line: {last[0]}")
    if not ready.is_set():
        return done(False, f"fastpipe exited with code {proc.returncode} before it was ready; last line: {last[0]}")
    try:
        proc.stdin.write(b"Q\n")
        proc.stdin.flush()
        proc.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        code = proc.wait(timeout=20)
        how = f"stopped with code {code}"
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        how = "did not stop on Q and was killed"
    done(True, f"engines loaded in {took:.1f} s; fastpipe {how}")


def thr_path(plan):
    """<engine without its last extension>.thr, as fastpipe's load_thresholds() builds it."""
    dot = plan.rfind(".")
    if dot != -1 and "/" not in plan[dot:]:
        plan = plan[:dot]
    return plan + ".thr"


def check_binary():
    if not os.path.isfile(FASTPIPE):
        return {"ok": False, "detail": "missing", "path": FASTPIPE}
    if not os.access(FASTPIPE, os.X_OK):
        return {"ok": False, "detail": "not executable", "path": FASTPIPE}
    return {"ok": True, "detail": "ok", "path": FASTPIPE}


_libs = {"t": 0.0, "r": None}
_libs_lock = threading.Lock()


def check_libraries():
    """Does the loader find every shared library fastpipe needs (`ldd`)? In a container that takes TensorRT from the
    host, a missing mount shows up here. A good answer is reused for 5 minutes, a bad one for 10 seconds."""
    now = time.monotonic()
    with _libs_lock:
        r = _libs["r"]
        if r is None or now - _libs["t"] >= (300 if r["ok"] else 10):
            r = _ldd()
            _libs.update(t=now, r=r)
        return r


def _ldd():
    if not os.path.isfile(FASTPIPE):
        return {"ok": True, "detail": "not checked: the binary is missing"}
    try:
        p = subprocess.run(["ldd", FASTPIPE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=5)
    except FileNotFoundError:
        return {"ok": True, "detail": "not checked: this system has no ldd"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "ldd gave no answer in 5 s"}
    except OSError as e:
        return {"ok": True, "detail": f"not checked: {e}"}
    lost = [line.split()[0] for line in p.stdout.decode("utf-8", "replace").splitlines() if "not found" in line]
    if lost:
        return {"ok": False, "detail": "not found: " + ", ".join(lost[:8])}
    if p.returncode != 0:
        return {"ok": True, "detail": "not checked: not a dynamically linked program"}
    return {"ok": True, "detail": "every library was found"}


def check_file(path):
    try:
        if not os.path.isfile(path):
            return {"ok": False, "detail": "missing", "path": path}
        if os.path.getsize(path) == 0:
            return {"ok": False, "detail": "empty", "path": path}
        if not os.access(path, os.R_OK):
            return {"ok": False, "detail": "not readable", "path": path}
    except OSError as e:
        return {"ok": False, "detail": str(e), "path": path}
    return {"ok": True, "detail": "ok", "path": path}


def check_thresholds(path):
    """Without this file fastpipe silently uses ArcFace R50's thresholds, which are wrong for any other model."""
    try:
        with open(path, "r", errors="replace") as f:
            words = f.read(4096).split()
    except FileNotFoundError:
        return {"ok": False, "detail": "missing", "path": path}
    except OSError as e:
        return {"ok": False, "detail": str(e), "path": path}
    got = {}
    for k, v in zip(words[0::2], words[1::2]):
        try:
            got[k] = float(v)
        except ValueError:
            break
    if "match_thr" not in got or "unknown_thr" not in got:
        return {"ok": False, "detail": "match_thr or unknown_thr not in the file", "path": path}
    return {"ok": True, "detail": f"match_thr {got['match_thr']:g}, unknown_thr {got['unknown_thr']:g}", "path": path}


def check_session(now):
    s = current()
    if s is None:
        return {"ok": True, "state": "idle", "detail": "no session"}
    r = {"ok": True, "state": "running", "detail": "", "cams": s.cams, "age_s": round(now - s.t_start, 1),
         "frames_in": s.frames_in, "results_out": s.results_out,
         "last_result_age_s": None if s.t_out is None else round(now - s.t_out, 1), "unanswered_s": 0.0}
    if not s.owner:
        r.update(standing=True, restarts=s.restarts)
        if not s.cams:      # FP_CAMERAS_EDIT and no camera yet: nothing to run
            r.update(state="idle", detail="the camera list is empty")
            r["cameras"] = []
            return r
    # network cameras, without their addresses (those may carry passwords). An offline camera does not fail the probe:
    # restarting the service would not bring a camera back.
    r["cameras"] = [dict({"cam": i, "id": s.ids[i]}, **(s.net[i] or {"state": "connecting"}))
                    for i, u in enumerate(s.urls) if u and s.record]
    proc, t_next = s.proc, s.t_next
    if proc is None:        # the standing session while fastpipe is not running
        if t_next is None:
            r.update(state="starting", detail="fastpipe has not been started yet")
        else:
            r.update(ok=False, state="restarting",
                     detail=f"{s.why}; it is started again in {max(0.0, t_next - now):.0f} s")
        return r
    code = proc.poll()
    t_wait = s.t_wait
    if code is not None:
        r.update(ok=False, state="exited", exit_code=code, detail=f"fastpipe exited with code {code}")
    elif not s.ready:
        late = now - s.t_start > START_GRACE_S
        r.update(ok=not late, state="starting",
                 detail=f"fastpipe has not reported ready for {now - s.t_start:.0f} s (grace {START_GRACE_S:g} s)")
    else:
        # how long frames have kept going in since the first one that no result followed
        waited = max(0.0, s.t_in - t_wait) if t_wait is not None else 0.0
        r["unanswered_s"] = round(waited, 1)
        # a network camera that is online sends frames by itself: how long since it came online or the last result
        t_net = s.t_net
        quiet = now - max(s.t_out or 0.0, t_net) if t_net is not None else 0.0
        if waited > STALL_S:
            r.update(ok=False, state="stalled",
                     detail=f"frames went in for {waited:.0f} s and no result came back (limit {STALL_S:g} s)")
        elif quiet > STALL_S:
            r.update(ok=False, state="stalled", unanswered_s=round(quiet, 1),
                     detail=f"a network camera is online and no result came back for {quiet:.0f} s (limit {STALL_S:g} s)")
        else:
            r["detail"] = "fastpipe is ready" if s.t_out is None else "results are arriving"
    return r


# The readiness rules. Every check must pass for 200; one failure gives 503.
#   binary          FP_BIN is a file this user may execute.
#   libraries       the loader finds every shared library FP_BIN needs (ldd). A good answer is reused for 5 minutes,
#                   a bad one for 10 s. Fails when TensorRT is neither in the image nor mounted from the host.
#   det_engine      FP_ENGINES/det_r384_fp16.plan is a readable file that is not empty.
#   rec_engine      FP_ENGINES/FP_REC, the same.
#   rec_thresholds  the .thr file beside the recogniser engine holds match_thr and unknown_thr.
#   gpu             nvidia-smi lists a GPU. One answer is reused for FP_GPU_CACHE_S seconds (10). No answer within
#                   FP_GPU_TIMEOUT_S seconds (5) fails. This shows the driver answers, not that CUDA or NVDEC work.
#   selfcheck       passes when off (the default). With FP_SELFCHECK=1 it fails while the one start-up engine load
#                   runs, and stays failed until the bridge restarts if that load failed.
#   session         idle      no session is open: passes.
#                   starting  fastpipe runs but has not reported ready: passes for FP_START_GRACE_S seconds (60).
#                   running   fastpipe reported ready: passes. No frames going in is not a failure, and neither is
#                             a network camera that is offline (it is listed under "cameras").
#                   stalled   frames kept going in for more than FP_STALL_S seconds (10) since the first frame that
#                             no result followed: fails. A gap of more than 2 s between frames restarts that clock.
#                             Also: a network camera is online and no result came back for FP_STALL_S seconds.
#                   exited    fastpipe ended on its own while the session was open: fails until that session is
#                             closed (the page sends stop or start, or disconnects).
#                   The standing session (FP_CAMERAS) is idle only while its camera list is empty, which
#                   FP_CAMERAS_EDIT allows. It adds "standing": true and "restarts": how often fastpipe has ended
#                   and been set to start again since the list last changed, and has one more state:
#                   restarting  fastpipe ended, or could not be started, and the wait before the next start runs:
#                             fails. `detail` says why and how long the wait still is.
# The file checks are read from disk on every request. Only the GPU answer is cached.
def readiness():
    now = time.monotonic()
    rec = f"{ENGINES}/{REC}"
    checks = {
        "binary": check_binary(),
        "libraries": check_libraries(),
        "det_engine": check_file(f"{ENGINES}/{DET}"),
        "rec_engine": check_file(rec),
        "rec_thresholds": check_thresholds(thr_path(rec)),
        "gpu": gpu_probe.get(),
        "selfcheck": {"ok": selfcheck["state"] in ("off", "passed"), "state": selfcheck["state"],
                      "detail": selfcheck["detail"]},
        "session": check_session(now),
    }
    failed = [name for name, c in checks.items() if not c["ok"]]
    out = {"ready": not failed, "failed": failed, "checks": checks}
    if faces is not None:       # not a check: a session runs without the database, it only forgets its faces
        out["faces"] = faces.status()
    return out


class WS:
    """Minimal RFC 6455 server side on an accepted connection."""

    def __init__(self, rfile, conn):
        self.rfile = rfile
        self.conn = conn
        self.lock = threading.Lock()
        self.open = True

    def _read(self, n):
        b = self.rfile.read(n)
        if b is None or len(b) < n:
            raise ConnectionError("closed")
        return b

    def recv(self):
        """Returns (opcode, payload) of the next complete message: 1 = text, 2 = binary. None when closed."""
        op0, parts = None, []
        while True:
            h = self._read(2)
            fin, op = h[0] & 0x80, h[0] & 0x0F
            masked, n = h[1] & 0x80, h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > (64 << 20):
                raise ConnectionError("frame too large")
            key = self._read(4) if masked else None
            data = self._read(n) if n else b""
            if key and n:
                k = (key * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, "little") ^ int.from_bytes(k, "little")).to_bytes(n, "little")
            if op == 8:
                return None
            if op == 9:
                self._send(10, data)
                continue
            if op == 10:
                continue
            if op:
                op0 = op
            parts.append(data)
            if fin:
                return op0, b"".join(parts) if len(parts) > 1 else parts[0]

    def _send(self, op, data):
        n = len(data)
        if n < 126:
            h = bytes([0x80 | op, n])
        elif n < 65536:
            h = bytes([0x80 | op, 126]) + struct.pack(">H", n)
        else:
            h = bytes([0x80 | op, 127]) + struct.pack(">Q", n)
        with self.lock:
            if self.open:
                try:
                    self.conn.sendall(h + data)
                except OSError:
                    self.open = False

    def send_text(self, s):
        self._send(1, s.encode())

    def send_binary(self, data):
        self._send(2, data)


class Client:
    """One WebSocket client. What is sent to it waits in a queue of its own and goes out on a thread of its own, so a
    client that reads slowly holds up nobody: not the other clients, not the thread that reads fastpipe. A client
    whose queue is full (SENDQ_MSGS messages or SENDQ_BYTES bytes) is closed."""

    def __init__(self, ws):
        self.ws = ws
        self.wants_results = True   # per connection, independent of session and video subscriptions; guarded by hub
        self.cv = threading.Condition()
        self.q = deque()            # (binary, payload)
        self.bytes = 0
        self.closed = False
        self.slow = False           # closed because its queue was full
        threading.Thread(target=self._writer, daemon=True).start()

    def send(self, text):
        self._put(False, text)

    def send_binary(self, data):
        self._put(True, data)

    def _put(self, binary, data):
        """Queue one message. Never waits."""
        with self.cv:
            if self.closed:
                return
            if len(self.q) < SENDQ_MSGS and self.bytes + len(data) <= SENDQ_BYTES:
                self.q.append((binary, data))
                self.bytes += len(data)
                self.cv.notify()
                return
            self.slow = True
        self.close()

    def _writer(self):
        while True:
            with self.cv:
                while not self.q and not self.closed:
                    self.cv.wait()
                if self.closed:
                    return
                binary, data = self.q.popleft()
                self.bytes -= len(data)
            if binary:
                self.ws.send_binary(data)
            else:
                self.ws.send_text(data)
            if not self.ws.open:        # the connection is gone
                return self.close()

    def close(self):
        """Drop what waits and shut the connection, which also ends the handler that reads from it."""
        with self.cv:
            self.closed = True
            self.q.clear()
            self.bytes = 0
            self.cv.notify()
        self.ws.open = False
        try:
            self.ws.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def valid_zones(msg):
    """The zones of a zones command that have at least 3 corners (the others are ignored)."""
    return [z for z in msg.get("zones", []) if len(z.get("pts", [])) >= 3][:255]


def zone_defs(zones):
    """The zones of a zones command, or of a camera in the FP_CAMERAS file, checked and tidied: a list of
    {"id": 1 to 255, "pts": [[x, y], ...]} with x and y from 0 to 1, each with its "name" if it has one. This is what
    is kept, shown to clients and turned into the control line. Zones with fewer than 3 corners are left out, as in
    valid_zones. ValueError when `zones` is not such a list."""
    bad = ValueError('"zones" is a list of {"id": 1 to 255, "pts": [[x, y], ...], "name": "Door"}: x and y are '
                     'numbers from 0 to 1, the name is optional')
    if not isinstance(zones, list):
        raise bad
    out = []
    try:
        for z in valid_zones({"zones": zones}):
            if type(z["id"]) is not int or not 1 <= z["id"] <= 255:
                raise bad
            d = {"id": z["id"], "pts": []}
            for x, y in z["pts"][:256]:
                if type(x) not in (int, float) or type(y) not in (int, float) or not math.isfinite(x + y):
                    raise bad
                d["pts"].append([round(min(max(float(x), 0.0), 1.0), 5), round(min(max(float(y), 0.0), 1.0), 5)])
            name = z.get("name")
            if name is not None and not isinstance(name, str):
                raise bad
            if name and name.strip():
                d["name"] = name.strip()[:60]
            out.append(d)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise bad from None
    return out


def zones_line(msg):
    cam = int(msg["cam"])
    zs = valid_zones(msg)
    out = ["Z", str(cam), str(len(zs))]
    for z in zs:
        pts = z["pts"][:256]
        out += [str(int(z["id"])), str(len(pts))]
        for x, y in pts:
            out += [f"{min(max(float(x), 0.0), 1.0):.5f}", f"{min(max(float(y), 0.0), 1.0):.5f}"]
    return " ".join(out)


def slot(msg, s):
    """The camera slot a command names, or ValueError."""
    cam = msg.get("cam")
    if not s.cams:
        raise ValueError("this session has no cameras yet")
    if type(cam) is not int or not 0 <= cam < s.cams:
        raise ValueError(f'"cam" is a camera slot of this session, a number from 0 to {s.cams - 1}')
    return cam


def start(client, mine, msg):
    """A client's start command; `mine` is the session it has. Returns the session it owns afterwards: the new one;
    `mine` when the command is refused (the client has been told why, and nothing has changed); or None when
    fastpipe could not be started."""
    claims = []                     # uploads this command resolved: kept until the new session holds them
    try:
        return _start(client, mine, msg, claims)
    finally:
        unclaim(claims)


def _start(client, mine, msg, claims):
    try:
        sources = msg.get("sources")
        if sources is not None:
            if not isinstance(sources, list):
                raise ValueError('"sources" is a list with one entry per camera')
            sources = [camera_source(s, claims) for s in sources]
        cams = len(sources) if sources is not None else int(msg.get("cams", 1))
        if not 1 <= cams <= MAX_CAMS:
            raise ValueError(f"one session takes 1 to {MAX_CAMS} cameras, not {cams}")
        zoom = max(0.2, min(1.0, float(msg.get("zoom", 1.0))))
    except (ValueError, TypeError, OverflowError) as e:
        client.send(json.dumps({"event": "error", "message": str(e)}))
        return mine
    taken = "Another page started the pipeline, so this one was stopped."
    stop_session(taken, by=client)  # one fastpipe at a time: the running session ends, whoever started it
    if SELFCHECK:                   # and the start-up self-check finishes first
        selfcheck_done.wait(SELFCHECK_TIMEOUT_S + 30)
    try:
        new = Session(cams, client, zoom, sources, record=msg.get("record") is not False)
        new.launch()
    except (OSError, ValueError, TypeError, OverflowError) as e:
        client.send(json.dumps({"event": "error", "message": str(e)}))
        return None
    stop_session(taken, new, by=client)     # stops a session that another page started in the meantime
    return new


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
        if what == "stop":          # ends the session this client started, never another client's
            if mine:
                with session_lock:
                    cur = session is mine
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
                    if name and isinstance(person, str) and person.strip() and faces is not None:
                        # ponytail: written even if this face is then not stored; POST /people writes it after
                        faces.person(name.strip()[:60], person.strip()[:200])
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
            raise ValueError('unknown "op": the commands are start, stop, camera, zones, enroll, forget, video, results, '
                             'camera_add and camera_remove')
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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _file(self, path, ctype):
        try:
            size = os.path.getsize(path)
            f = open(path, "rb")
        except OSError:
            self.send_error(404)
            return
        with f:
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_error(416)
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = f.read(min(left, 1 << 18))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)
            except OSError:
                pass

    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _people(self):
        """POST /people: see the top of this file. Nothing here holds hub."""
        if self.headers.get("X-FP-Upload") != "1":
            return self._json(403, {"error": "the request needs the header X-FP-Upload: 1"})
        if STANDING:
            return self._json(409, {"error": "this service runs a fixed list of cameras (FP_CAMERAS): start it without "
                                             "the list to add people from photos"})
        if faces is None or faces.status()["state"] != "ready":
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
            faces.person(who, name)     # after the face: faces.py made the person's row with it
        log("a person was added from a photo")
        return self._json(200, {"employee_id": who, "name": name, "label": label})

    def do_POST(self):
        """POST /upload: see the top of this file. The body may stay unread when a request is refused, so the
        connection always ends after the answer. Nothing here holds hub."""
        global uploads_busy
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
            while len(uploads) + uploads_busy >= UPLOAD_KEEP:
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
            uploads_busy += 1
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
                uploads_busy -= 1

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
        if path in ("/", "/index.html", "/enroll"):       # /enroll: the same page, with "Add a person" open
            return self._file(os.path.join(HERE, "index.html"), "text/html; charset=utf-8")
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

    def _ws(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in self.headers.get("Upgrade", "").lower():
            self.send_error(400)
            return
        # only pages served by this bridge may drive the pipeline
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if origin and origin.split("://")[-1] != host:
            self.send_error(403)
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.close_connection = True
        ws = WS(self.rfile, self.connection)
        client = Client(ws)
        log("browser connected")
        with hub:       # in one step: a viewer's session event comes first, and nothing after it is missed
            s = current() if STANDING else None
            if s:
                client.send(session_event(s))
            clients.add(client)
        mine = None
        try:
            while True:
                m = ws.recv()
                if m is None:
                    break
                op, data = m
                if op == 2:         # a frame for a slot that does not exist, or with no session, is ignored
                    if mine and mine.alive and len(data) > 8:
                        cam, _key, _r, seq = struct.unpack_from("<BBHI", data)
                        mine.frame(cam, seq, data[8:])
                    continue
                mine = command(client, mine, data)
        except (ConnectionError, OSError, ValueError, KeyError) as e:
            log("browser connection ended:", e)
        finally:
            client.close()
            with hub:
                clients.discard(client)
                s = current()
                if s:               # a camera whose video only this client took stops its relay
                    for cam in [cam for cam, subs in s.video.items() if client in subs]:
                        s.set_video(client, cam, False)
            if mine:
                with session_lock:
                    cur = session is mine
                if cur:
                    stop_session()
            log("browser disconnected" + (": it did not keep up with its messages" if client.slow else ""))


def reset_uploads():
    """An empty folder for uploads, readable by this user only: whatever an earlier run left there goes."""
    os.makedirs(UPLOADS, mode=0o700, exist_ok=True)
    os.chmod(UPLOADS, 0o700)
    for name in os.listdir(UPLOADS):
        p = os.path.join(UPLOADS, name)
        try:
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        except OSError:
            pass


def main():
    global session, faces
    cameras = load_cameras(CAMERAS_FILE) if STANDING else None      # a list that cannot be used ends the bridge here
    reset_uploads()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    log(f"bridge listening on http://{HOST}:{PORT}  (fastpipe: {FASTPIPE})")
    if HOST not in ("127.0.0.1", "localhost"):
        log("the bridge has no login: whoever can reach this port can run the pipeline")
    if SELFCHECK:
        threading.Thread(target=run_selfcheck, daemon=True).start()
    if FACES_DB:
        try:
            from faces import Faces     # needs psycopg; only imported when the faces are kept
        except ImportError as e:
            sys.exit(f"FP_DB is set, and the Python package psycopg (version 3) is missing: {e}")

        def faces_loaded():             # the database answered after fastpipe was ready: give it the faces now
            with hub:
                s = current()
                if s is not None and s.alive and s.ready and not s.gone:
                    s.load_faces()
        faces = Faces(FACES_DB, FACE_KEY, MODEL, log, faces_loaded)
        log(f"faces are kept in PostgreSQL for the recogniser {MODEL}" if FACE_KEY else
            "FP_DB is set and FP_FACE_KEY is not: faces are not kept")
    if STANDING:
        # the standing session exists from here on, so a client always finds one; run_standing starts fastpipe
        session = s = standing_session(cameras)
        log(f"standing session: {len(cameras)} cameras ({', '.join(s.ids)}) from {CAMERAS_FILE}"
            + (". Clients may change the list (FP_CAMERAS_EDIT)" if CAMERAS_EDIT else ""))
        if CAMERAS_EDIT and HOST not in ("127.0.0.1", "localhost"):
            log("whoever can reach this port can add and remove cameras")
        threading.Thread(target=run_standing, daemon=True).start()
    if os.environ.get("FP_WATCH_STDIN"):
        # started over ssh: when the connection goes away (stdin closes), stop the pipeline and exit
        def watch():
            try:
                while sys.stdin.buffer.read(4096):
                    pass
            except OSError:
                pass
            log("launcher went away, stopping")
            stop_session()
            os._exit(0)
        threading.Thread(target=watch, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_session()


if __name__ == "__main__":
    main()
