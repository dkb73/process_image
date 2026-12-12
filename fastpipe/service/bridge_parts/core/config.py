"""The bridge's settings: read from the environment once, when the bridge starts. bridge.py says what each variable
is for."""
import os
import re
import time

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))     # the folder of bridge.py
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
# enroll_photo (bridge_parts/sessions/photo.py). Seconds:
PHOTO_WAIT_S = 30.0         # fastpipe plays the upload and a face is chosen within this, or the photo is refused
PHOTO_LOOK_S = 2.0          # results looked at after the first face, before the face is chosen
PHOTO_NO_FACE_S = 8.0       # results for this long and no face in them: the photo has none
PHOTO_ANSWER_S = 10.0       # fastpipe answers an enroll within this
PHOTO_TRIES = 5             # how often fastpipe is asked to store the face, a second apart
PIPE_SLOTS = 64             # camera slots one fastpipe is started with, at most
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
RECORD_DB = os.environ.get("FP_RECORD_DB", "")                      # PostgreSQL address: write who was where there
SEARCH = os.environ.get("FP_SEARCH", "").rstrip("/")                # the person search, for GET /search/people/...
if SEARCH and not re.fullmatch(r"https?://[^/?#\s]+", SEARCH):
    raise SystemExit("FP_SEARCH is the address of the person search and nothing after it, like http://127.0.0.1:8766")
SEARCH_TIMEOUT_S = 8.0                                              # the search gives a query 5 seconds
VIDEO_MAX = 16 << 20                                                # a video piece of this size or more is not sent
# A client with this many messages waiting, or this many bytes, is too slow and is closed. The count is 10 seconds
# of results from every camera slot the bridge allows, at 30 a second, and never less than 2000.
SENDQ_MSGS = max(2000, 300 * MAX_CAMS)
SENDQ_BYTES = 64 << 20
T_BOOT = time.monotonic()
VIDEO_MODE = 2 if VIDEO == "drawn" else 1       # the mode of "V <cam> <mode>": 2 boxes drawn in, 1 the camera's own video
