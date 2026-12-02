#!/usr/bin/env python3
"""Bridge between the browser test page and the GPU pipeline (runs in WSL next to fastpipe; standard library only).

Browser --WebSocket--> bridge --one pipe per camera--> fastpipe --stdout JSON lines--> bridge --WebSocket--> browser
IP camera --RTSP--> fastpipe (the bridge only passes the address on)

  GET /            the test page (index.html)
  GET /clips       JSON list of test clips on the laptop
  GET /clip/<name> one test clip (byte ranges supported)
  GET /ws          WebSocket
      text   {"op":"start","cams":N,"zoom":0.5} | {"op":"start","sources":[null,"rtsp://...",{"url":"rtsp://...","id":"gate"}]}
             {"op":"camera","cam":i,"url":"rtsp://..."|null,"id":"gate"}      attach or detach an IP camera while running
             {"op":"zones","cam":i,"zones":[{"id":1,"pts":[[x,y],...]}]}
             {"op":"enroll","cam":i,"track":t,"label":l,"name":"Asha"} | {"op":"stop"}
      binary [u8 cam][u8 key][u16 0][u32 frame number] + one H.264 access unit (Annex B), for cameras with no address
      back   fastpipe's result and event lines, unchanged, plus {"event":"log"|"stopped"|"error",...}
  GET /presence    who is in each camera and zone, one record per second (presence.py has the rules):
                   [{"CamID":"0","ZoneID":"1","Time_stamp":"2026-12-03T10:15:42Z","Users":["Asha"],"Unknown":2},...]
                   ?since=<unix seconds> for every second from then on (default: the newest finished second),
                   ?cam=<CamID> and ?zone=<ZoneID> to filter
  GET /healthz     liveness: 200 while the bridge answers. No GPU call
  GET /readyz      readiness: 200 when a session can run (binary, engines, thresholds, GPU, running session), else 503.
                   The JSON body lists every check. The rules are above readiness() below.

Environment: FP_PORT, FP_HOST (address to listen on, default loopback), FP_BIN, FP_ENGINES, FP_REC, FP_CLIPS, FP_PIPES,
FP_MAX_CAMS (camera slots one session may ask for, default 16, at most 64), FP_START_GRACE_S, FP_STALL_S, FP_GPU_CACHE_S, FP_GPU_TIMEOUT_S, FP_SELFCHECK, FP_SELFCHECK_TIMEOUT_S.
The bridge has no login: whoever can reach the port can run the pipeline and read the probes.
"""
import base64
import hashlib
import json
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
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
PIPES = os.environ.get("FP_PIPES", "/tmp/fplive")               # folder for the camera pipes
MAX_CAMS = max(1, min(64, int(os.environ.get("FP_MAX_CAMS", "16"))))   # camera slots one session may ask for
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# readiness (GET /readyz); the rules are above readiness()
START_GRACE_S = float(os.environ.get("FP_START_GRACE_S", "60"))     # a new session may take this long to report ready
STALL_S = float(os.environ.get("FP_STALL_S", "10"))                 # frames going in this long with no result = stalled
INPUT_GAP_S = 2.0                                                   # frames further apart than this: the input paused
GPU_CACHE_S = float(os.environ.get("FP_GPU_CACHE_S", "10"))         # one nvidia-smi answer is reused this long
GPU_TIMEOUT_S = float(os.environ.get("FP_GPU_TIMEOUT_S", "5"))      # nvidia-smi slower than this counts as no GPU
SELFCHECK = os.environ.get("FP_SELFCHECK", "0") not in ("", "0")    # load the engines once when the bridge starts
SELFCHECK_TIMEOUT_S = float(os.environ.get("FP_SELFCHECK_TIMEOUT_S", "120"))
T_BOOT = time.monotonic()
presence = Presence()       # per-second summary of the current session's results, for GET /presence


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def camera_url(u):
    """A network camera address fit to hand to the pipeline, or ValueError. Only rtsp:// and rtsps://, and no blanks
    or control characters: the address travels to fastpipe on one control line."""
    if not isinstance(u, str) or not re.fullmatch(r"rtsps?://[\x21-\x7e]{1,480}", u):
        raise ValueError("a camera address must look like rtsp://user:password@host:554/path, with no blanks")
    return u


def camera_source(s):
    """One entry of start's "sources": None (frames are pushed), an address, or {"url":..., "id":...}."""
    if s is None:
        return None
    if isinstance(s, dict):
        cid = s.get("id")
        if cid is not None and not (isinstance(cid, str) and re.fullmatch(r"[\x20-\x7e]{1,64}", cid)):
            raise ValueError("a camera id is 1 to 64 plain characters")
        return None if s.get("url") is None and cid is None else {"url": s.get("url") and camera_url(s["url"]), "id": cid}
    return {"url": camera_url(s), "id": None}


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
            "--out", f"{pipes}/out", "--tag", "live"]


class Session:
    """One running fastpipe process and its camera pipes. Only one exists at a time (one GPU)."""

    def __init__(self, cams, send, zoom=1.0, sources=None):
        self.cams = cams
        self.send = send            # send(text) to the browser
        # per camera slot: its network address (None = frames are pushed over the WebSocket), the id to report it
        # under, and the last state fastpipe reported for a network camera
        self.urls = [None] * cams
        self.ids = [str(i) for i in range(cams)]
        self.net = [None] * cams
        self.t_net = None           # since when at least one network camera has been online
        for i, s in enumerate(sources or []):
            if s:
                self.urls[i] = s["url"]
                self.ids[i] = s["id"] or str(i)
        presence.reset()            # a new session: its seconds start empty
        for i, cid in enumerate(self.ids):
            presence.set_camera(i, cid)
        self.alive = True
        self.ready = False
        # for GET /readyz (monotonic seconds)
        self.t_start = time.monotonic()
        self.t_in = 0.0             # last frame handed to fastpipe
        self.t_wait = None          # first frame of the current run of input that no result has followed yet
        self.t_out = None           # last result line from fastpipe
        self.frames_in = 0
        self.results_out = 0
        self.queues = [queue.Queue() for _ in range(cams)]
        os.makedirs(PIPES, exist_ok=True)
        self.paths = []
        for i in range(cams):
            p = f"{PIPES}/cam{i}.h264"
            if os.path.exists(p):
                os.unlink(p)
            os.mkfifo(p)
            self.paths.append(p)
        args = fastpipe_args(PIPES, cams, zoom)
        log("starting", " ".join(args))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     cwd=os.path.dirname(os.path.dirname(FASTPIPE)))
        self.stdin_lock = threading.Lock()
        threading.Thread(target=self._stdout, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()

    def _stdout(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if not self.ready and line.startswith('{"event":"ready"'):
                # fastpipe has opened its ends of the pipes: connect ours, then tell the browser to start sending
                for i in range(self.cams):
                    threading.Thread(target=self._writer, args=(i,), daemon=True).start()
                self.ready = True
                for i, u in enumerate(self.urls):       # the network cameras this session was started with
                    if u:
                        self.control(f"C {i} {u}")
            elif line.startswith('{"event":"camera"'):
                self._camera_event(line)
            elif line.startswith('{"cam"'):     # a result line: the pipeline is answering
                self.t_out = time.monotonic()
                self.results_out += 1
                self.t_wait = None
                presence.feed(line, time.time())
            self.send(line)
        code = self.proc.wait()
        log("fastpipe exited", code)
        if self.alive:
            self.alive = False
            self.send(json.dumps({"event": "stopped", "code": code}))

    def _stderr(self):
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                log("[fastpipe]", line)
                self.send(json.dumps({"event": "log", "line": line[:300]}))

    def _camera_event(self, line):
        """fastpipe says a network camera is connecting, online or offline."""
        try:
            m = json.loads(line)
            i = int(m["cam"])
        except (ValueError, KeyError, TypeError):
            return
        if not 0 <= i < self.cams:
            return
        self.net[i] = {k: m.get(k) for k in ("state", "w", "h", "fps", "codec", "detail")}
        self._net_clock()
        log(f"camera {i} {m.get('state')} {m.get('detail') or ''}".rstrip())

    def _net_clock(self):
        online = any(c and c["state"] == "online" for c in self.net)
        if not online:
            self.t_net = None
        elif self.t_net is None:
            self.t_net = time.monotonic()

    def camera(self, i, url, cam_id=None):
        """Attach a network camera to slot i, or detach it (url None): the slot takes pushed frames again."""
        if not 0 <= i < self.cams:
            raise ValueError(f"this session has camera slots 0 to {self.cams - 1}")
        self.urls[i] = url
        if cam_id:
            self.ids[i] = cam_id
            presence.set_camera(i, cam_id)
        if url is None:
            self.net[i] = None
            self._net_clock()
        if self.ready:          # before that, the ready handler sends every address
            self.control(f"C {i} {url or '-'}")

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
        if not self.alive:
            return
        try:
            with self.stdin_lock:
                self.proc.stdin.write((line + "\n").encode())
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def stop(self):
        if not self.alive:
            return
        self.control("Q")
        self.alive = False
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        log("session stopped")


session = None
session_lock = threading.Lock()


def stop_session(reason=None):
    global session
    with session_lock:
        s, session = session, None
    if s:
        if reason and s.alive:      # tell the page that owned it why its boxes stop
            s.send(json.dumps({"event": "stopped", "code": 0, "reason": reason}))
        s.stop()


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
    with session_lock:
        s = session
    if s is None:
        return {"ok": True, "state": "idle", "detail": "no session"}
    r = {"ok": True, "state": "running", "detail": "", "cams": s.cams, "age_s": round(now - s.t_start, 1),
         "frames_in": s.frames_in, "results_out": s.results_out,
         "last_result_age_s": None if s.t_out is None else round(now - s.t_out, 1), "unanswered_s": 0.0}
    # network cameras, without their addresses (those may carry passwords). An offline camera does not fail the probe:
    # restarting the service would not bring a camera back.
    r["cameras"] = [dict({"cam": i, "id": s.ids[i]}, **(s.net[i] or {"state": "connecting"}))
                    for i, u in enumerate(s.urls) if u]
    code = s.proc.poll()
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
    return {"ready": not failed, "failed": failed, "checks": checks}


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


def valid_zones(msg):
    """The zones of a zones command that have at least 3 corners (the others are ignored)."""
    return [z for z in msg.get("zones", []) if len(z.get("pts", [])) >= 3][:255]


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
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/ws":
            return self._ws()
        if path == "/healthz":
            return self._json(200, {"status": "ok", "uptime_s": round(time.monotonic() - T_BOOT, 1)})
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
        if path in ("/", "/index.html"):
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
        global session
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
        log("browser connected")
        mine = None
        try:
            while True:
                m = ws.recv()
                if m is None:
                    break
                op, data = m
                if op == 2:
                    if mine and mine.alive and len(data) > 8:
                        cam, _key, _r, seq = struct.unpack_from("<BBHI", data)
                        mine.frame(cam, seq, data[8:])
                    continue
                msg = json.loads(data.decode())
                what = msg.get("op")
                if what == "start":
                    stop_session("Another page started the pipeline, so this one was stopped.")
                    if SELFCHECK:       # one fastpipe at a time on the GPU: let the start-up self-check finish
                        selfcheck_done.wait(SELFCHECK_TIMEOUT_S + 30)
                    try:
                        sources = msg.get("sources")
                        if sources is not None:
                            if not isinstance(sources, list):
                                raise ValueError('"sources" is a list with one entry per camera')
                            sources = [camera_source(s) for s in sources]
                        cams = len(sources) if sources is not None else int(msg.get("cams", 1))
                        if not 1 <= cams <= MAX_CAMS:
                            raise ValueError(f"one session takes 1 to {MAX_CAMS} cameras, not {cams}")
                        zoom = max(0.2, min(1.0, float(msg.get("zoom", 1.0))))
                        mine = Session(cams, ws.send_text, zoom, sources)
                    except (OSError, ValueError, TypeError) as e:
                        mine = None
                        ws.send_text(json.dumps({"event": "error", "message": str(e)}))
                        continue
                    with session_lock:
                        session = mine
                elif what == "stop":
                    stop_session()
                    mine = None
                    ws.send_text(json.dumps({"event": "stopped", "code": 0}))
                elif what == "camera" and mine:
                    try:
                        url = msg.get("url")
                        cid = (camera_source({"url": None, "id": msg.get("id")}) or {}).get("id")
                        mine.camera(int(msg["cam"]), camera_url(url) if url is not None else None, cid)
                    except (ValueError, KeyError, TypeError) as e:      # the session goes on; only this request failed
                        ws.send_text(json.dumps({"event": "camera", "cam": msg.get("cam"), "state": "rejected",
                                                 "detail": str(e)}))
                elif what == "zones" and mine:
                    mine.control(zones_line(msg))
                    presence.set_zones(int(msg["cam"]), [{"id": int(z["id"])} for z in valid_zones(msg)])
                elif what == "enroll" and mine:
                    mine.control(f"E {int(msg['cam'])} {int(msg['track'])} {int(msg['label'])}")
                    name = msg.get("name")
                    if isinstance(name, str) and name.strip():      # the name GET /presence reports for this person
                        presence.set_name(int(msg["label"]), name.strip()[:60])
        except (ConnectionError, OSError, ValueError, KeyError) as e:
            log("browser connection ended:", e)
        finally:
            ws.open = False
            if mine:
                with session_lock:
                    cur = session is mine
                if cur:
                    stop_session()
            log("browser disconnected")


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    log(f"bridge listening on http://{HOST}:{PORT}  (fastpipe: {FASTPIPE})")
    if HOST not in ("127.0.0.1", "localhost"):
        log("the bridge has no login: whoever can reach this port can run the pipeline")
    if SELFCHECK:
        threading.Thread(target=run_selfcheck, daemon=True).start()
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
