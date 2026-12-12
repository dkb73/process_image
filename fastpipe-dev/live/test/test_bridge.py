#!/usr/bin/env python3
"""Tests for fastpipe/service/bridge.py with fake_fastpipe.py in place of the pipeline: no GPU, no camera, and no network beyond
this machine's loopback address (standard library only).

Each test class starts bridge.py as a process of its own, on a free port, with its own folders in the temporary
directory. FP_BIN points at a two-line script that runs the fake.

run: python3 test_bridge.py        (about a minute)

Bridge starts with FP_VIDEO=raw unless a test says video=None (the default, drawn): the older tests are about raw video.

Not covered here: the real pipeline, a camera, a browser. The video is made-up bytes with H.264 headers, except in
RealVideo, which needs ffmpeg and is skipped without it.
"""
import base64
import glob
import http.client
import http.server
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "fastpipe", "service")     # bridge.py and its parts
sys.path.insert(0, HERE)
sys.path.insert(0, LIVE)
# the parts of bridge.py, only for the tests of its parts; the sessions run in a process of their own
from bridge_parts.cameras.listfile import check_cameras, save_cameras  # noqa: E402
from bridge_parts.cameras.zones import zone_defs, zones_line  # noqa: E402
from bridge_parts.core.config import SENDQ_MSGS  # noqa: E402
from bridge_parts.core.log import no_address  # noqa: E402
from bridge_parts.sessions import video  # noqa: E402
from bridge_parts.sessions.session import Session  # noqa: E402
from bridge_parts.web.client import Client  # noqa: E402
from bridge_parts.web.websocket import WS  # noqa: E402
import rtsp_session  # noqa: E402

SECRET = "s3cret"
GATE = f"rtsp://user:{SECRET}@10.0.0.5:554/s1"          # never connected to: the fake only takes the text
LOBBY = "rtsp://10.0.0.6/live"
LEFT = {"id": 1, "name": "Door", "pts": [[0, 0], [0.5, 0], [0.5, 1], [0, 1]]}
RIGHT = {"id": 2, "pts": [[0.5, 0], [1, 0], [1, 1], [0.5, 1]]}


def until(what, timeout=10.0, step=0.05):
    """Call what() until it returns something true, and return that. AssertionError after `timeout` seconds."""
    t0 = time.monotonic()
    while True:
        r = what()
        if r:
            return r
        if time.monotonic() - t0 > timeout:
            raise AssertionError(f"did not happen within {timeout:g} s")
        time.sleep(step)


def event(kind, /, **fields):
    return lambda m: isinstance(m, dict) and m.get("event") == kind and all(m.get(k) == v for k, v in fields.items())


def result(cam=None):
    return lambda m: isinstance(m, dict) and "event" not in m and (cam is None or m.get("cam") == cam)


def binary(m):
    return isinstance(m, bytes)


def parse_piece(data):
    """A video piece as bridge.py documents it. Returns (header fields, [(frame number, key, bytes), ...])."""
    assert data[:4] == b"FPV1", data[:8]
    cam, codec, n, w, h, fps, t = struct.unpack_from("<BBHHHId", data, 4)
    at = 24 + 16 * n
    frames = []
    for i in range(n):
        seq, size, key = struct.unpack_from("<QIB3x", data, 24 + 16 * i)
        frames.append((seq, key, data[at:at + size]))
        at += size
    assert at == len(data), (at, len(data))
    return {"cam": cam, "codec": codec, "n": n, "w": w, "h": h, "fps": fps, "t": t}, frames


def make_h264(path, gops=3, gop=15, size=40):
    """A raw H.264 file by its headers only (not decodable): `gops` groups of one key frame and gop - 1 others. Every
    frame has its own filler byte. Returns the frames as a cutter must return them: [(key, bytes)]."""
    sc = b"\x00\x00\x00\x01"
    sps, pps = sc + b"\x67\x42\xc0\x1f\xab", sc + b"\x68\xce\x3c\x80"
    frames = []
    for k in range(gops * gop):
        fill = bytes([k % 250 + 2]) * size
        if k % gop == 0:
            frames.append((True, sps + pps + sc + b"\x65\x88" + fill))     # parameter sets ride with the key frame
        else:
            frames.append((False, sc + b"\x41\x9a" + fill))
    with open(path, "wb") as f:
        f.write(b"".join(d for _, d in frames))
    return frames


class Viewer(rtsp_session.WS):
    """A WebSocket client that keeps everything it is sent: text messages parsed (dict), binary ones as bytes."""

    def __init__(self, port):
        super().__init__("127.0.0.1", port)
        self.cv = threading.Condition()
        self.msgs = []
        self.pos = 0                # wait() looks from here on
        self.closed = False
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                h = self.f.read(2)
                if len(h) < 2:
                    break
                op, n = h[0] & 0x0F, h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self.f.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self.f.read(8))[0]
                data = self.f.read(n)
                if op == 8 or len(data) < n:
                    break
                if op in (1, 2):
                    with self.cv:
                        self.msgs.append(json.loads(data) if op == 1 else data)
                        self.cv.notify_all()
        except (OSError, ValueError):
            pass
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def raw(self, payload, op=1):
        """Send one message exactly as given: text (op 1) or binary (op 2)."""
        if isinstance(payload, str):
            payload = payload.encode()
        n, mask = len(payload), os.urandom(4)
        if n < 126:
            head = bytes([0x80 | op, 0x80 | n])
        elif n < 65536:
            head = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
        else:
            head = bytes([0x80 | op, 0x80 | 127]) + struct.pack(">Q", n)
        with self.lock:
            self.s.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def wait(self, what, timeout=10.0):
        """The next message `what` accepts, looking on from where the last wait() stopped."""
        t_end = time.monotonic() + timeout
        with self.cv:
            while True:
                while self.pos < len(self.msgs):
                    m = self.msgs[self.pos]
                    self.pos += 1
                    if what(m):
                        return m
                left = t_end - time.monotonic()
                if left <= 0 or self.closed:
                    tail = [m if isinstance(m, dict) else f"<{len(m)} bytes>" for m in self.msgs[-6:]]
                    raise AssertionError(f"no such message within {timeout:g} s (closed: {self.closed}); last: {tail}")
                self.cv.wait(left)

    def got(self, what, start=0):
        with self.cv:
            return [m for m in self.msgs[start:] if what(m)]

    def mark(self):
        with self.cv:
            return len(self.msgs)

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()


def free_port():
    """A port of this machine nothing listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    """bridge.py as a process on a free port, with the fake pipeline behind it and folders of its own."""

    def __init__(self, cameras=None, env=None, wait=True, video="raw"):
        self.dir = tempfile.mkdtemp(prefix="fpbridge")
        self.pipes = os.path.join(self.dir, "pipes")
        self.ctl = os.path.join(self.dir, "control.log")
        self.pidfile = os.path.join(self.dir, "fake.pid")
        self.logfile = os.path.join(self.dir, "bridge.log")
        os.makedirs(os.path.join(self.dir, "build"))
        os.makedirs(os.path.join(self.dir, "engines"))
        fake = os.path.join(self.dir, "build", "fastpipe")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "{HERE}/fake_fastpipe.py" "$@"\n')
        os.chmod(fake, 0o755)
        # /readyz wants the engine files to exist; a session starts without them
        for name, text in (("det_r384_fp16.plan", "x"), ("rec_edgeface_s_fp16.plan", "x"),
                           ("rec_edgeface_s_fp16.thr", "match_thr 0.58\nunknown_thr 0.38\n")):
            with open(os.path.join(self.dir, "engines", name), "w") as f:
                f.write(text)
        self.port = free_port()
        e = {k: v for k, v in os.environ.items() if not k.startswith(("FP_", "FAKE_"))}
        e.update(FP_PORT=str(self.port), FP_HOST="127.0.0.1", FP_BIN=fake, FP_ENGINES=os.path.join(self.dir, "engines"),
                 FP_PIPES=self.pipes, FP_CLIPS=self.dir, FP_GPU_TIMEOUT_S="2", FAKE_CTL_LOG=self.ctl,
                 FAKE_PID_FILE=self.pidfile)
        if cameras is not None:
            e["FP_CAMERAS"] = os.path.join(self.dir, "cameras.json")
            with open(e["FP_CAMERAS"], "w") as f:
                f.write(cameras if isinstance(cameras, str) else json.dumps(cameras))
        if video:
            e["FP_VIDEO"] = video
        e.update(env or {})
        self.out = open(self.logfile, "wb")
        self.proc = subprocess.Popen([sys.executable, os.path.join(LIVE, "bridge.py")], env=e, stdin=subprocess.DEVNULL,
                                     stdout=self.out, stderr=subprocess.STDOUT)
        self.viewers = []
        if wait:
            try:
                until(lambda: self.proc.poll() is not None or self.up(), 15)
                assert self.proc.poll() is None, "bridge.py ended: " + self.log()
            except AssertionError:
                self.close()
                raise

    def up(self):
        try:
            return self.get("/healthz")[0] == 200
        except OSError:
            return False

    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def session(self):
        return self.get("/readyz")[1]["checks"]["session"]

    def upload(self, data, name="clip.mp4", header=True, length=True):
        """POST /upload; returns (status, JSON answer)."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.putrequest("POST", "/upload", skip_accept_encoding=True)
            if header:
                c.putheader("X-FP-Upload", "1")
            if name is not None:
                c.putheader("X-FP-Name", name)
            if length:
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def uploads(self):
        try:
            return sorted(os.listdir(os.path.join(self.pipes, "uploads")))
        except OSError:
            return []

    def viewer(self):
        v = Viewer(self.port)
        self.viewers.append(v)
        return v

    def hang_up(self):
        """Close every client this test opened."""
        for v in self.viewers:
            v.close()
        self.viewers = []

    def controls(self, start=0):
        """The control lines the fake pipeline has received, oldest first (of every run of it)."""
        try:
            with open(self.ctl) as f:
                return f.read().splitlines()[start:]
        except OSError:
            return []

    def pieces(self):
        return glob.glob(os.path.join(self.pipes, "*.fpv*"))

    def log(self):
        self.out.flush()
        with open(self.logfile, errors="replace") as f:
            return f.read()

    def close(self):
        self.hang_up()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        text = self.log()
        self.out.close()
        shutil.rmtree(self.dir, ignore_errors=True)
        return text


class Owner(unittest.TestCase):
    """No FP_CAMERAS: one session, owned by the WebSocket that sent start."""

    @classmethod
    def setUpClass(cls):
        cls.h264 = tempfile.mkdtemp(prefix="fph264")
        cls.frames = make_h264(os.path.join(cls.h264, "clip.h264"))
        cls.b = Bridge(env={"FAKE_H264": os.path.join(cls.h264, "clip.h264")})

    @classmethod
    def tearDownClass(cls):
        text = cls.b.close()
        shutil.rmtree(cls.h264, ignore_errors=True)
        assert SECRET not in text and "10.0.0.5" not in text, "the bridge's log names a camera address"
        assert "Traceback" not in text, text

    def tearDown(self):
        self.b.hang_up()            # the owner leaving ends its session
        until(lambda: self.b.session()["state"] == "idle")

    def start(self, sources=(GATE, None)):
        v = self.b.viewer()
        v.raw(json.dumps({"op": "start", "sources": list(sources)}))
        self.assertEqual(v.wait(event("ready"))["cams"], len(sources))
        return v

    def test_owner_can_disable_results_before_start_without_stopping_presence(self):
        v = self.b.viewer()
        v.raw('{"op":"results","on":false}')
        v.wait(event("results", on=False))
        v.raw('{"op":"results","on":"false"}')     # invalid command must not change the preference
        v.wait(event("error"))
        v.raw(json.dumps({"op": "start", "sources": [{"url": GATE, "id": "gate"}]}))
        v.wait(event("ready"))
        since = int(time.time()) + 1
        until(lambda: self.b.get(f"/presence?cam=gate&since={since}")[1])
        v.raw('{"op":"results","on":true}')
        v.wait(event("results", on=True))
        self.assertFalse(any(result()(m) for m in v.msgs[:v.pos]))
        v.wait(result(0))

    def test_sources_give_results(self):
        v = self.b.viewer()
        v.raw(json.dumps({"op": "start", "sources": [{"url": GATE, "id": "gate"}, None]}))
        self.assertEqual(v.wait(event("ready"))["cams"], 2)
        on = v.wait(event("camera", cam=0, state="online"))
        self.assertEqual((on["w"], on["h"], on["codec"]), (1280, 720, "h264"))
        r = v.wait(result(0))
        self.assertEqual(len(r["b"]), 2)
        self.assertTrue(all(len(b) == 9 for b in r["b"]))      # the ninth is the match score
        self.assertEqual([b[4] for b in r["b"]], [1, 2])
        s = self.b.session()
        self.assertEqual((s["state"], s["cams"]), ("running", 2))
        self.assertEqual([(c["id"], c["state"]) for c in s["cameras"]], [("gate", "online")])
        self.assertNotIn("standing", s)
        self.assertEqual(v.got(event("session")), [])           # that event is for viewers of a standing session
        v.raw('{"op":"stop"}')
        v.wait(event("stopped", code=0))
        self.assertEqual(self.b.session()["state"], "idle")

    def test_second_start_takes_over(self):
        a = self.start()
        a.wait(result(0))
        b = self.start([LOBBY])
        self.assertIn("Another page", a.wait(event("stopped"))["reason"])
        b.wait(result(0))
        mark, n0 = a.mark(), len(self.b.controls())
        a.raw(json.dumps({"op": "zones", "cam": 0, "zones": [LEFT]}))
        self.assertIn("no session", a.wait(event("error"))["message"])
        a.close()                           # the page that lost its session leaves: the other one's goes on
        time.sleep(0.6)
        self.assertEqual(a.got(result(), mark), [])
        b.wait(result(0))
        r = self.b.session()
        self.assertEqual((r["state"], r["cams"]), ("running", 1))
        self.assertEqual(self.b.controls(n0), [])                # its zones did not reach the other page's session

    def test_refused_start_changes_nothing(self):
        a = self.start()
        a.wait(result(0))
        mark = a.mark()
        a.raw(json.dumps({"op": "start", "cams": 999}))             # the client's own session stays
        self.assertIn("cameras", a.wait(event("error"))["message"])
        b = self.b.viewer()
        b.raw(json.dumps({"op": "start", "sources": "gate"}))       # and so does another client's
        self.assertIn("sources", b.wait(event("error"))["message"])
        b.raw(json.dumps({"op": "start", "sources": [{"url": GATE, "id": ""}]}))
        self.assertIn("camera id", b.wait(event("error"))["message"])
        a.raw('{"op":"zones","cam":0,"zones":[]}')                  # still the owner of a running session
        a.wait(event("zones", cam=0))
        a.wait(result(0))
        self.assertEqual(a.got(event("stopped"), mark), [])
        r = self.b.session()
        self.assertEqual((r["state"], r["cams"]), ("running", 2))

    def test_stop_from_another_client(self):
        a = self.start()
        a.wait(result(0))
        mark, n0 = a.mark(), len(self.b.controls())
        b = self.b.viewer()
        b.raw('{"op":"stop"}')
        self.assertEqual(b.wait(event("stopped")), {"event": "stopped", "code": 0})
        time.sleep(0.5)
        a.wait(result(0))
        self.assertEqual(a.got(event("stopped"), mark), [])
        self.assertEqual(self.b.session()["state"], "running")
        self.assertEqual(self.b.controls(n0), [])                # nothing reached the pipeline

    def test_own_second_start(self):
        a = self.start()
        a.wait(result(0))
        mark = a.mark()
        a.raw(json.dumps({"op": "start", "sources": [LOBBY]}))
        self.assertEqual(a.wait(event("ready"))["cams"], 1)
        a.wait(event("camera", cam=0, state="online"))
        a.wait(result(0))
        self.assertEqual(a.got(event("stopped"), mark), [])       # "Another page..." is for another page
        r = self.b.session()
        self.assertEqual((r["state"], r["cams"]), ("running", 1))

    def test_pipeline_that_ends_by_itself(self):
        v = self.start()
        v.wait(result(0))
        with open(self.b.pidfile) as f:
            os.kill(int(f.read()), signal.SIGKILL)
        stopped = v.wait(event("stopped"))
        self.assertEqual(stopped, {"event": "stopped", "code": -signal.SIGKILL})       # nobody starts it again
        r = self.b.session()
        self.assertEqual((r["ok"], r["state"], r["exit_code"]), (False, "exited", -signal.SIGKILL))
        v.raw('{"op":"video","cam":0,"on":true}')
        self.assertEqual(v.wait(event("video"))["state"], "rejected")
        v.raw('{"op":"stop"}')
        v.wait(event("stopped", code=0))
        self.assertEqual(self.b.session()["state"], "idle")

    def test_raw_mode_is_announced(self):
        v = self.start()
        self.assertEqual(v.got(event("ready"))[0]["video"], "raw")
        v.raw('{"op":"video","cam":0,"on":true}')
        on = v.wait(event("video", cam=0))
        self.assertEqual((on["state"], on["drawn"]), ("on", False))
        piece = v.wait(binary)
        self.assertEqual(parse_piece(piece)[0]["codec"], 1)
        v.raw('{"op":"video","cam":1,"on":true}')
        self.assertEqual(v.wait(event("video", cam=1))["state"], "rejected")        # pushed slot: as before
        self.assertIn("V 0 1", self.b.controls())

    def test_zone_names_follow_the_zone_line(self):
        v = self.start()
        n0 = len(self.b.controls())
        v.raw(json.dumps({"op": "zones", "cam": 0, "zones": [dict(LEFT, name=" Door "), RIGHT, dict(LEFT, id=3, name="Caf\u00e9")]}))
        v.wait(event("zones", cam=0))
        lines = self.b.controls(n0)
        b64 = lambda t: base64.b64encode(t.encode()).decode()
        self.assertTrue(lines[0].startswith("Z 0 3 1 4"), lines)
        door, cafe = b64("Door"), b64("Caf\u00e9")
        self.assertEqual(lines[1:], [f"ZN 0 1 {door}", f"ZN 0 3 {cafe}"])    # none for the unnamed zone
        v.raw('{"op":"zones","cam":0,"zones":[]}')
        v.wait(event("zones", cam=0, count=0))
        self.assertEqual(len(self.b.controls(n0)), 4)                               # a Z line and nothing else

    def test_largest_zones_command(self):
        v = self.start()
        corners = [[round(k / 256, 4), round((k * 7 % 256) / 256, 4)] for k in range(256)]
        v.raw(json.dumps({"op": "zones", "cam": 0, "zones": [{"id": i, "pts": corners} for i in range(1, 256)]}))
        self.assertEqual(v.wait(event("zones", cam=0))["count"], 255)
        line = self.b.controls()[-1].split()
        self.assertEqual((line[:5], len(line)), (["Z", "0", "255", "1", "256"], 3 + 255 * (2 + 512)))
        v.raw('{"op":"zones","cam":0,"zones":[]}')
        self.assertEqual(v.wait(event("zones", cam=0))["count"], 0)
        v.wait(result(0))

    def test_another_client_sees_nothing(self):
        other = self.b.viewer()
        v = self.start()
        v.wait(result(0))
        time.sleep(0.5)
        self.assertEqual(other.got(lambda m: True), [])

    def test_video_pieces(self):
        v = self.start()
        n0 = len(self.b.controls())
        v.raw('{"op":"video","cam":0,"on":true}')
        self.assertEqual(v.wait(event("video", cam=0))["state"], "on")
        seen = []
        for _ in range(3):
            head, frames = parse_piece(v.wait(binary))
            self.assertEqual((head["cam"], head["codec"], head["w"], head["h"], head["fps"]), (0, 1, 1280, 720, 30000))
            self.assertEqual(head["n"], len(frames))
            self.assertLess(abs(head["t"] - time.time()), 30)
            seen += frames
        seqs = [seq for seq, _, _ in seen]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))      # nothing lost between pieces
        for seq, key, data in seen:         # the frames of the file, in order, each under its result's frame number
            self.assertEqual((bool(key), data), self.frames[seq % len(self.frames)])
        got = {m["seq"] for m in v.got(result(0))}
        self.assertTrue(set(seqs) <= got)
        v.raw('{"op":"video","cam":0,"on":false}')
        self.assertEqual(v.wait(event("video", cam=0))["state"], "off")
        time.sleep(1.5)
        self.assertEqual(v.got(binary, v.pos), [])                              # not one piece after that answer
        self.assertEqual(self.b.pieces(), [])                                   # every file was deleted
        self.assertEqual([c for c in self.b.controls(n0) if c.startswith("V")], ["V 0 1", "V 0 0"])
        self.assertEqual(v.got(lambda m: isinstance(m, dict) and "file" in m), [])     # no server path went out
        v.wait(result(0))

    def test_video_rejected(self):
        v = self.b.viewer()
        v.raw('{"op":"video","cam":0,"on":true}')
        self.assertEqual(v.wait(event("video"))["state"], "rejected")           # no session yet
        v.raw(json.dumps({"op": "start", "sources": [GATE, None]}))
        v.wait(event("ready"))
        v.raw('{"op":"video","cam":1,"on":true}')
        r = v.wait(event("video", cam=1))
        self.assertEqual(r["state"], "rejected")                                # a slot that takes pushed video
        self.assertIn("pushed", r["detail"])
        v.raw('{"op":"video","cam":7,"on":true}')
        self.assertEqual(v.wait(event("video", cam=7))["state"], "rejected")    # no such slot
        self.assertEqual([c for c in self.b.controls() if c.startswith("V 1") or c.startswith("V 7")], [])
        v.wait(result(0))

    def test_camera_change_ends_video(self):
        v = self.start()
        n0 = len(self.b.controls())
        v.raw('{"op":"video","cam":0,"on":true}')
        v.wait(event("video", cam=0, state="on"))
        v.wait(binary)
        v.raw(json.dumps({"op": "camera", "cam": 0, "url": LOBBY}))
        off = v.wait(event("video", cam=0, state="off"))
        self.assertIn("changed", off["detail"])
        mark = v.pos
        until(lambda: self.b.controls(n0)[-2:] == ["V 0 0", "C 0 " + LOBBY])
        v.raw(json.dumps({"op": "camera", "cam": 0, "url": None}))
        self.assertEqual(v.wait(event("camera", cam=0, state="offline"))["detail"], "detached")
        v.raw('{"op":"video","cam":0,"on":true}')
        self.assertEqual(v.wait(event("video", cam=0))["state"], "rejected")
        v.raw('{"op":"camera","cam":Infinity,"url":null}')
        self.assertEqual(v.wait(event("camera", state="rejected"))["cam"], None)
        self.assertEqual(v.got(binary, mark), [])

    def test_bad_messages_keep_the_connection(self):
        v = self.b.viewer()
        for bad in ('{"op":"start","cams":0}', '{"op":"start","cams":"two"}', '{"op":"start","cams":Infinity}',
                    '{"op":"start","sources":"rtsp://x"}', '{"op":"start","sources":[5]}',
                    '{"op":"start","sources":["http://10.0.0.5/"]}', '{"op":"start","zoom":[1]}',
                    '{"op":"zones","cam":0,"zones":[]}', '{"op":"enroll","cam":0,"track":1,"label":1}'):
            v.raw(bad)
            self.assertTrue(v.wait(event("error"))["message"], bad)
        v.raw(json.dumps({"op": "start", "sources": [GATE, None]}))
        v.wait(event("ready"))
        zone = '{"id":1,"pts":[[0,0],[1,0],[1,1]]}'
        for bad in ("this is not JSON", "[1,2,3]", '"start"', '{"no":"op"}', '{"op":"dance"}', '{"op":5}',
                    b"\xff\xfe\x00not text",
                    # zones
                    '{"op":"zones","zones":[%s]}' % zone, '{"op":"zones","cam":"0","zones":[%s]}' % zone,
                    '{"op":"zones","cam":2,"zones":[%s]}' % zone, '{"op":"zones","cam":-1,"zones":[%s]}' % zone,
                    '{"op":"zones","cam":true,"zones":[%s]}' % zone, '{"op":"zones","cam":0}',
                    '{"op":"zones","cam":0,"zones":5}', '{"op":"zones","cam":0,"zones":[5]}',
                    '{"op":"zones","cam":0,"zones":[{"pts":[[0,0],[1,0],[1,1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":"1","pts":[[0,0],[1,0],[1,1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":0,"pts":[[0,0],[1,0],[1,1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":256,"pts":[[0,0],[1,0],[1,1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":[[0,0],[1,0],"x"]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":[[0,0],[1,0],[1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":[[0,0],[1,0],["a","b"]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":[[NaN,0],[1,0],[1,1]]}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":"abcd"}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"pts":7}]}',
                    '{"op":"zones","cam":0,"zones":[{"id":1,"name":5,"pts":[[0,0],[1,0],[1,1]]}]}',
                    # enroll
                    '{"op":"enroll"}', '{"op":"enroll","cam":0,"label":1}', '{"op":"enroll","cam":0,"track":1}',
                    '{"op":"enroll","cam":9,"track":1,"label":1}', '{"op":"enroll","cam":0,"track":"1","label":1}',
                    '{"op":"enroll","cam":0,"track":-1,"label":1}', '{"op":"enroll","cam":0,"track":1,"label":300}',
                    '{"op":"enroll","cam":0,"track":1,"label":-1}', '{"op":"enroll","cam":0,"track":1,"label":1.5}',
                    '{"op":"enroll","cam":Infinity,"track":1,"label":1}',
                    '{"op":"enroll","cam":0,"track":1,"label":1,"name":["a"]}',
                    # video
                    '{"op":"video"}', '{"op":"video","cam":0}', '{"op":"video","cam":"0","on":true}',
                    '{"op":"video","cam":0,"on":"yes"}', '{"op":"video","cam":0,"on":1}'):
            n0 = v.mark()
            v.raw(bad)
            self.assertTrue(v.wait(event("error"))["message"], bad)
            self.assertEqual(len(v.got(event("error"), n0)), 1, bad)
        n0 = len(self.b.controls())
        # binary messages that are no frame of this session are ignored
        v.raw(struct.pack("<BBHI", 9, 1, 0, 0) + b"\x00\x00\x00\x01\x65", op=2)
        v.raw(b"\x01\x02\x03", op=2)
        v.raw(struct.pack("<BBHI", 0, 1, 0, 0) + b"\x00\x00\x00\x01\x65", op=2)      # slot 0 is a network camera
        # and the connection still works: a pushed frame, zones, results
        v.raw(struct.pack("<BBHI", 1, 1, 0, 4242) + b"\x00\x00\x00\x01\x65\x88", op=2)
        self.assertEqual(v.wait(result(1))["seq"], 4242)
        v.raw(json.dumps({"op": "zones", "cam": 0, "zones": [LEFT, RIGHT]}))
        self.assertEqual(v.wait(event("zones", cam=0))["count"], 2)
        v.wait(result(0))
        self.assertEqual([c.split()[:3] for c in self.b.controls(n0)], [["Z", "0", "2"], ["ZN", "0", "1"]])   # nothing bad got through
        self.assertEqual(self.b.session()["state"], "running")

    def test_zones_and_names(self):
        v = self.b.viewer()
        v.raw(json.dumps({"op": "start", "sources": [{"url": GATE, "id": "gate"}]}))
        v.wait(event("ready"))
        t0 = int(time.time())
        v.raw(json.dumps({"op": "zones", "cam": 0, "zones": [LEFT, RIGHT, {"id": 9, "pts": [[0, 0], [1, 1]]}]}))
        self.assertEqual(v.wait(event("zones", cam=0))["count"], 2)             # two corners are no zone
        self.assertEqual(self.b.controls()[-2], "Z 0 2 1 4 0.00000 0.00000 0.50000 0.00000 0.50000 1.00000 0.00000 "
                         "1.00000 2 4 0.50000 0.00000 1.00000 0.00000 1.00000 1.00000 0.50000 1.00000")
        r = v.wait(lambda m: result(0)(m) and all(b[7] for b in m["b"]))
        for b in r["b"]:
            self.assertEqual(b[7], 1 if (b[0] + b[2]) / 2 < 640 else 2)
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 1, "label": 7, "name": " Asha "}))
        self.assertEqual(v.wait(event("enrolled"))["label"], 7)
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 99, "label": 8, "name": "Ghost"}))
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 2, "label": 8}))
        v.wait(event("enroll_failed", track=99))
        v.wait(lambda m: result(0)(m) and [b[6] for b in m["b"]] == [7, 8])
        recs = until(lambda: [r for r in self.b.get(f"/presence?since={t0}&cam=gate")[1] if "Asha" in r["Users"]])
        self.assertIn(recs[0]["ZoneID"], ("1", "2"))
        time.sleep(1.2)
        users = {u for r in self.b.get(f"/presence?since={t0}")[1] for u in r["Users"]}
        self.assertEqual(users, {"Asha", "user_8"})             # a name counts only if its face was stored
        self.assertEqual(v.got(event("zones_set")) + v.got(event("name")), [])  # those are for a standing session


class Standing(unittest.TestCase):
    """FP_CAMERAS: the bridge runs the session, every WebSocket is a viewer."""

    @classmethod
    def setUpClass(cls):
        cls.t0 = int(time.time())
        cls.b = Bridge(cameras=[{"id": "gate", "url": GATE, "zones": [LEFT, RIGHT]}, {"url": LOBBY}],
                       env={"FAKE_LEAK": "1"})
        try:        # before any client connects: the session runs and GET /presence fills
            cls.early = until(lambda: cls.b.get(f"/presence?since={cls.t0}")[1], 15)
        except AssertionError:
            cls.b.close()
            raise

    @classmethod
    def tearDownClass(cls):
        text = cls.b.close()
        assert SECRET not in text and "10.0.0.5" not in text, "the bridge's log names a camera address"
        assert "Traceback" not in text, text

    def tearDown(self):
        self.b.hang_up()

    def test_presence_fills_with_no_client(self):
        self.assertEqual({r["CamID"] for r in self.early}, {"gate", "1"})
        self.assertEqual({r["ZoneID"] for r in self.early if r["CamID"] == "gate"}, {"1", "2"})    # zones of the file
        for stamp in {r["Time_stamp"] for r in self.early}:        # two faces a second, in one zone or the other
            gate = [r for r in self.early if (r["CamID"], r["Time_stamp"]) == ("gate", stamp)]
            self.assertEqual(sum(r["Unknown"] for r in gate), 2)
        self.assertEqual(self.b.controls()[:2], ["C 0 " + GATE, "C 1 " + LOBBY])
        self.assertTrue(self.b.controls()[2].startswith("Z 0 2 1 4 0.00000 0.00000 0.50000"))

    def test_viewer_gets_session_then_results(self):
        v = self.b.viewer()
        v.wait(result(0))
        v.wait(result(1))
        s = v.msgs[0]
        self.assertEqual((s["event"], s["standing"], s["ready"], s["cams"]), ("session", True, True, 2))
        self.assertEqual([(c["cam"], c["id"], c["state"], c["w"], c["h"], c["codec"]) for c in s["cameras"]],
                         [(0, "gate", "online", 1280, 720, "h264"), (1, "1", "online", 1280, 720, "h264")])
        self.assertEqual(s["zones"]["0"], [dict(LEFT, pts=[[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]]),
                                           dict(RIGHT, pts=[[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]])])
        self.assertNotIn("rtsp", json.dumps(s))
        self.assertEqual(len(v.got(event("session"))), 1)
        r = self.b.session()
        self.assertEqual((r["state"], r["standing"], r["restarts"], r["ok"]), ("running", True, 0, True))

    def test_start_stop_camera_are_refused(self):
        v = self.b.viewer()
        v.wait(event("session"))
        for refused in ({"op": "start", "cams": 1}, {"op": "stop"}, {"op": "camera", "cam": 0, "url": None},
                        {"op": "camera", "cam": 0, "url": LOBBY}):
            v.raw(json.dumps(refused))
            self.assertIn("fixed list", v.wait(event("error"))["message"])
        v.raw(struct.pack("<BBHI", 0, 1, 0, 7) + b"\x00\x00\x00\x01\x65", op=2)    # a viewer cannot push video
        v.wait(result(0))
        self.assertEqual(self.b.session()["state"], "running")
        self.assertEqual([c for c in self.b.controls() if c.startswith("C")], ["C 0 " + GATE, "C 1 " + LOBBY])
        self.assertEqual(v.got(event("stopped")), [])

    def test_list_cannot_be_changed_without_the_setting(self):
        v = self.b.viewer()
        self.assertEqual(v.wait(event("session"))["editable"], False)
        for refused in ({"op": "camera_add", "url": LOBBY, "id": "x"}, {"op": "camera_remove", "cam": 0}):
            v.raw(json.dumps(refused))
            self.assertIn("FP_CAMERAS_EDIT", v.wait(event("error"))["message"])
        v.wait(result(1))
        self.assertEqual(len(self.b.get("/readyz")[1]["checks"]["session"]["cameras"]), 2)
        self.assertEqual(v.got(event("stopped")), [])

    def test_two_viewers_and_one_leaves(self):
        a, b = self.b.viewer(), self.b.viewer()
        for v in (a, b):
            v.wait(event("session"))
            v.wait(result(0))
            v.wait(result(1))
        n = self.b.session()["results_out"]
        a.close()
        time.sleep(0.5)
        s = self.b.session()
        self.assertEqual(s["state"], "running")
        self.assertGreater(s["results_out"], n)
        mark = b.mark()
        time.sleep(0.5)
        self.assertGreater(len(b.got(result(), mark)), 15)      # 2 cameras x 30 a second
        self.assertEqual(self.b.session()["restarts"], 0)
        self.assertNotIn("Q", self.b.controls())

    def test_zones_reach_every_viewer(self):
        a, b = self.b.viewer(), self.b.viewer()
        a.wait(event("session"))
        b.wait(event("session"))
        a.raw(json.dumps({"op": "zones", "cam": 1, "zones": [dict(RIGHT, name="  Till  "), LEFT]}))
        want = [{"id": 2, "pts": [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]], "name": "Till"},
                {"id": 1, "pts": [[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]], "name": "Door"}]
        for v in (a, b):
            self.assertEqual(v.wait(event("zones_set", cam=1))["zones"], want)
        for v in (a, b):
            self.assertEqual(v.wait(event("zones", cam=1))["count"], 2)        # fastpipe's own answer, to everybody
        b.wait(lambda m: result(1)(m) and all(x[7] for x in m["b"]))
        c = self.b.viewer()
        self.assertEqual(c.wait(event("session"))["zones"]["1"], want)
        t0 = int(time.time())
        until(lambda: [r for r in self.b.get(f"/presence?since={t0}&cam=1")[1] if r["ZoneID"] in ("1", "2")])
        a.raw('{"op":"zones","cam":1,"zones":[]}')                              # cleared for everybody
        self.assertEqual(b.wait(event("zones_set", cam=1))["zones"], [])
        self.assertNotIn("1", self.b.viewer().wait(event("session"))["zones"])

    def test_names_reach_every_viewer(self):
        a, b = self.b.viewer(), self.b.viewer()
        a.wait(event("session"))
        b.wait(event("session"))
        t0 = int(time.time())
        a.raw(json.dumps({"op": "enroll", "cam": 0, "track": 2, "label": 5, "name": "alice"}))
        for v in (a, b):
            v.wait(event("enrolled", cam=0, track=2, label=5))
            self.assertEqual(v.wait(event("name"))["name"], "alice")
        b.raw(json.dumps({"op": "enroll", "cam": 0, "track": 77, "label": 6, "name": "bob"}))
        for v in (a, b):
            v.wait(event("enroll_failed", label=6))
        b.raw(json.dumps({"op": "enroll", "cam": 1, "track": 1, "label": 9}))          # no name: no name event
        a.wait(event("enrolled", label=9))
        time.sleep(0.3)
        self.assertEqual([(m["label"], m["name"]) for m in a.got(event("name"))], [(5, "alice")])
        self.assertEqual(self.b.viewer().wait(event("session"))["names"], {"5": "alice"})
        until(lambda: [r for r in self.b.get(f"/presence?since={t0}&cam=gate")[1] if "alice" in r["Users"]])

    def test_video_for_viewers(self):
        a, b = self.b.viewer(), self.b.viewer()
        a.wait(event("session"))
        b.wait(event("session"))
        n0 = len(self.b.controls())
        a.raw('{"op":"video","cam":0,"on":true}')
        a.wait(event("video", cam=0, state="on"))
        b.raw('{"op":"video","cam":0,"on":true}')
        b.wait(event("video", cam=0, state="on"))
        pa = a.wait(binary)
        head, frames = parse_piece(pa)
        self.assertEqual((head["cam"], head["codec"], head["n"]), (0, 1, len(frames)))
        until(lambda: pa in b.got(binary))                      # the same bytes to both
        a.raw('{"op":"video","cam":0,"on":false}')
        a.wait(event("video", cam=0, state="off"))
        mark = a.pos
        b.wait(binary)
        parse_piece(b.wait(binary))
        self.assertEqual(a.got(binary, mark), [])
        self.assertEqual([c for c in self.b.controls(n0) if c.startswith("V")], ["V 0 1"])     # still one subscriber
        b.close()                                               # the last subscriber goes away
        until(lambda: [c for c in self.b.controls(n0) if c.startswith("V")] == ["V 0 1", "V 0 0"])
        until(lambda: self.b.pieces() == [])
        a.wait(result(0))
        self.assertEqual(a.got(lambda m: isinstance(m, dict) and "file" in m), [])

    def test_results_are_independent_per_viewer_and_from_video(self):
        dashboard = self.b.viewer()
        dashboard.wait(result(0))
        dashboard.raw('{"op":"results","on":false}')
        dashboard.wait(event("results", on=False))
        off = dashboard.pos
        interactive = self.b.viewer()              # a fresh connection still gets results by default
        interactive.wait(result(0))
        interactive.wait(result(1))
        dashboard.raw('{"op":"video","cam":0,"on":true}')
        dashboard.wait(event("video", cam=0, state="on"))
        self.assertEqual(parse_piece(dashboard.wait(binary))[0]["cam"], 0)
        dashboard.raw('{"op":"results","on":true}')
        dashboard.wait(event("results", on=True))
        self.assertFalse(any(result()(m) for m in dashboard.msgs[off:dashboard.pos]))
        dashboard.wait(result(1))

    def test_viewers_come_and_go(self):
        n0, errors = len(self.b.controls()), []

        def churn(k):
            try:
                for i in range(6):
                    v, cam = Viewer(self.b.port), (k + i) % 2
                    try:
                        v.wait(event("session"))
                        v.raw(json.dumps({"op": "video", "cam": cam, "on": True}))
                        if i % 2:
                            v.raw(json.dumps({"op": "zones", "cam": 1, "zones": [LEFT] if k % 2 else []}))
                        v.wait(result(cam))
                        if i % 3 == 0:
                            v.raw(json.dumps({"op": "video", "cam": cam, "on": False}))
                        time.sleep(0.05 * (k % 4))
                    finally:
                        v.close()
            except Exception as e:
                errors.append(repr(e))

        threads = [threading.Thread(target=churn, args=(k,), daemon=True) for k in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        v = self.b.viewer()
        v.wait(event("session"))
        v.raw('{"op":"zones","cam":1,"zones":[]}')
        v.wait(event("zones_set", cam=1))
        for cam in (0, 1):      # a relay went on with a camera's first subscriber and off with its last, in that order
            def relay():
                lines = [c for c in self.b.controls(n0) if c.startswith(f"V {cam} ")]
                return lines if lines and lines[-1] == f"V {cam} 0" else None
            lines = until(relay)
            self.assertEqual(lines, [f"V {cam} 1", f"V {cam} 0"] * (len(lines) // 2))
            v.wait(result(cam))
        until(lambda: self.b.pieces() == [])
        r = self.b.session()
        self.assertEqual((r["state"], r["restarts"]), ("running", 0))
        time.sleep(1.2)
        self.assertEqual(v.got(binary), [])

    def test_bad_messages_from_a_viewer(self):
        v = self.b.viewer()
        v.wait(event("session"))
        for bad in ("nonsense", '{"op":"zones","cam":5,"zones":[]}', '{"op":"zones","cam":0,"zones":{}}',
                    '{"op":"enroll","cam":0,"track":1,"label":"x"}', '{"op":"video","cam":0,"on":null}'):
            v.raw(bad)
            self.assertTrue(v.wait(event("error"))["message"])
        v.raw('{"op":"video","cam":5,"on":true}')
        self.assertEqual(v.wait(event("video", cam=5))["state"], "rejected")
        v.wait(result(1))
        self.assertEqual(self.b.session()["state"], "running")

    def test_no_address_reaches_a_viewer(self):
        v = self.b.viewer()
        v.wait(result(0))
        self.assertNotIn(SECRET, json.dumps(v.got(lambda m: isinstance(m, dict))))
        self.assertNotIn(SECRET, json.dumps(self.b.get("/readyz")[1]))
        self.assertIn("C 0 " + GATE, self.b.controls())         # the fake did get it, and named it on stderr


class Restart(unittest.TestCase):
    """FP_CAMERAS: fastpipe ends and is started again."""

    def bridge(self, cameras, **env):
        b = Bridge(cameras=cameras, env=env)

        def close():
            text = b.close()
            self.assertNotIn(SECRET, text)
            self.assertNotIn("Traceback", text)

        self.addCleanup(close)
        return b

    def test_killed_pipeline_comes_back_with_its_settings(self):
        b = self.bridge([{"id": "gate", "url": GATE, "zones": [LEFT]}, {"id": "lobby", "url": LOBBY}], FAKE_LEAK="1")
        v = b.viewer()
        self.assertTrue(until(lambda: v.msgs and v.msgs[0])["standing"])
        v.wait(result(1))
        v.raw('{"op":"video","cam":1,"on":true}')
        v.wait(event("video", cam=1, state="on"))
        v.raw(json.dumps({"op": "zones", "cam": 1, "zones": [RIGHT]}))
        v.wait(event("zones", cam=1))
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 1, "label": 3, "name": "carol"}))
        v.wait(event("name", label=3, name="carol"))
        parse_piece(v.wait(binary))
        t0 = int(time.time())
        until(lambda: [r for r in b.get(f"/presence?since={t0}&cam=gate")[1] if "carol" in r["Users"]])
        n0 = len(b.controls())
        with open(b.pidfile) as f:
            pid = int(f.read())
        t_kill = time.monotonic()
        os.kill(pid, signal.SIGKILL)
        stopped = v.wait(event("stopped"))
        self.assertEqual((stopped["code"], stopped["restart_s"]), (-signal.SIGKILL, 2))
        s = v.wait(event("session"))
        self.assertEqual((s["ready"], s["names"], sorted(s["zones"])), (False, {}, ["0", "1"]))
        self.assertEqual([c["state"] for c in s["cameras"]], ["offline", "offline"])
        code, body = b.get("/readyz")
        r = body["checks"]["session"]
        self.assertEqual((code, r["ok"], r["state"], r["standing"], r["restarts"]), (503, False, "restarting", True, 1))
        self.assertIn("session", body["failed"])
        self.assertIn("exited with code -9", r["detail"])
        # a viewer that connects while fastpipe is down is told so, and may already set things
        w = b.viewer()
        self.assertEqual(w.wait(event("session"))["ready"], False)
        w.raw(json.dumps({"op": "enroll", "cam": 0, "track": 1, "label": 1}))
        self.assertIn("not running", w.wait(event("error"))["message"])
        w.raw(json.dumps({"op": "zones", "cam": 0, "zones": [LEFT, RIGHT]}))
        self.assertEqual(len(v.wait(event("zones_set", cam=0))["zones"]), 2)
        self.assertEqual(v.wait(event("ready"))["cams"], 2)
        self.assertGreater(time.monotonic() - t_kill, 1.9)                      # it waited its 2 s
        v.wait(event("camera", cam=1, state="online"))
        parse_piece(v.wait(binary))                                             # the video relay is on again
        self.assertEqual({(m["cam"], m["count"]) for m in until(lambda: len(v.got(event("zones"))) >= 3 and
                                                               v.got(event("zones")))[-2:]}, {(0, 2), (1, 1)})
        after = [c.split()[:3] for c in b.controls(n0)]
        self.assertEqual(after[:7], [["C", "0", GATE], ["C", "1", LOBBY], ["Z", "0", "2"], ["ZN", "0", "1"],
                                     ["Z", "1", "1"], ["V", "1", "1"]])
        r = b.session()
        self.assertEqual((r["ok"], r["state"], r["restarts"]), (True, "running", 1))
        self.assertEqual(b.viewer().wait(event("session"))["names"], {})
        t1 = int(time.time()) + 1
        time.sleep(4.2)                     # the seconds from t1 on are finished: nobody is called carol any more
        recs = b.get(f"/presence?since={t1}&cam=gate")[1]
        self.assertTrue(recs)
        self.assertEqual({u for r in recs for u in r["Users"]}, set())
        # the second the pipeline died in was finished under her name, not as a person nobody named
        self.assertEqual({u for r in b.get(f"/presence?since={t0}&cam=gate")[1] for u in r["Users"]}, {"carol"})
        text = json.dumps(v.got(lambda m: isinstance(m, dict)))
        self.assertNotIn(SECRET, text)
        self.assertIn("address hidden", text)                   # the fake named the address; the bridge blanked it

    def test_set_before_the_pipeline_is_ready(self):
        # 4 s: the first GET /readyz waits for nvidia-smi, which takes 1.7 s on a GPU nothing else has open
        b = self.bridge([{"url": GATE, "zones": [LEFT]}, {"url": LOBBY}], FAKE_READY_DELAY_S="4")
        v = b.viewer()
        s = v.wait(event("session"))
        self.assertEqual((s["ready"], [c["state"] for c in s["cameras"]]), (False, ["connecting", "connecting"]))
        r = b.session()
        self.assertEqual((r["ok"], r["state"], r["standing"], r["restarts"]), (True, "starting", True, 0))
        v.raw('{"op":"video","cam":1,"on":true}')
        v.wait(event("video", cam=1, state="on"))
        v.raw(json.dumps({"op": "zones", "cam": 1, "zones": [LEFT, RIGHT]}))
        v.wait(event("zones_set", cam=1))
        self.assertEqual(b.controls(), [])                      # nothing is handed over before fastpipe is ready
        v.wait(event("ready"), 15)
        v.wait(event("camera", cam=1, state="online"))
        parse_piece(v.wait(binary))
        self.assertEqual([c.split()[:3] for c in b.controls()],
                         [["C", "0", GATE], ["C", "1", LOBBY], ["Z", "0", "1"], ["ZN", "0", "1"],
                          ["Z", "1", "2"], ["ZN", "1", "1"], ["V", "1", "1"]])
        self.assertEqual(len(v.got(event("session"))), 1)       # ready is what says the pipeline is up

    def test_waits_get_longer(self):
        b = self.bridge([{"url": LOBBY}], FAKE_EXIT_AFTER_S="0.4")
        v = b.viewer()
        first = v.wait(event("stopped"), 15)
        self.assertEqual((first["code"], first["restart_s"]), (3, 2))
        self.assertEqual(v.wait(event("stopped"), 15)["restart_s"], 4)
        self.assertEqual(b.session()["restarts"], 2)
        self.assertEqual(len(v.got(event("session"))), 3)       # at the start, and after each stop

    def test_wait_is_short_again_after_a_good_run(self):
        b = self.bridge([{"url": LOBBY}], FAKE_EXIT_AFTER_S="1.5", FP_RESTART_OK_S="0.5")
        v = b.viewer()
        self.assertEqual([v.wait(event("stopped"), 15)["restart_s"] for _ in range(2)], [2, 2])

    def test_pipeline_that_cannot_start(self):
        b = self.bridge([{"url": LOBBY}], FP_BIN="/nonexistent/build/fastpipe")
        v = b.viewer()
        self.assertEqual(v.wait(event("session"))["ready"], False)
        r = until(lambda: b.session()["restarts"] >= 1 and b.session())
        self.assertEqual((r["ok"], r["state"], r["standing"]), (False, "restarting", True))
        self.assertIn("could not be started", r["detail"])
        self.assertEqual(b.get("/healthz")[0], 200)

    def test_after_the_self_check(self):
        b = self.bridge([{"url": LOBBY}], FP_SELFCHECK="1")
        v = b.viewer()
        v.wait(result(0))
        checks = b.get("/readyz")[1]["checks"]
        self.assertEqual(checks["selfcheck"]["state"], "passed")
        self.assertEqual((checks["session"]["state"], checks["session"]["restarts"]), ("running", 0))


class EditList(unittest.TestCase):
    """FP_CAMERAS with FP_CAMERAS_EDIT: clients add and remove cameras, and the bridge writes the file."""

    def bridge(self, cameras, **env):
        b = Bridge(cameras=cameras, env=dict({"FP_CAMERAS_EDIT": "1"}, **env))
        self.file = os.path.join(b.dir, "cameras.json")

        def close():
            text = b.close()
            for part in (SECRET, "10.0.0.5", "10.0.0.6"):
                self.assertNotIn(part, text)
            self.assertNotIn("Traceback", text)

        self.addCleanup(close)
        return b

    def saved(self):
        with open(self.file) as f:
            return json.load(f)

    def test_add_remove_and_start_from_nothing(self):
        t0 = int(time.time())
        b = self.bridge([{"id": "gate", "url": GATE, "zones": [LEFT]}])
        v = b.viewer()
        s = v.wait(event("session"))
        self.assertEqual((s["editable"], s["cams"]), (True, 1))
        v.wait(result(0))
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 1, "label": 3, "name": "carol"}))
        v.wait(event("name", label=3, name="carol"))
        v.raw('{"op":"video","cam":0,"on":true}')
        v.wait(event("video", cam=0, state="on"))
        until(lambda: b.get(f"/presence?since={t0}&cam=gate")[1])

        # add a camera: saved, and the pipeline is started again with both
        n0 = len(b.controls())
        v.raw(json.dumps({"op": "camera_add", "url": LOBBY, "id": "lobby"}))
        self.assertEqual(v.wait(event("video", cam=0, state="off"))["detail"], "the camera list was changed")
        stopped = v.wait(event("stopped"))
        self.assertEqual((stopped["code"], stopped["restart_s"]), (None, 0))
        s = v.wait(event("session"))
        self.assertEqual((s["cams"], s["ready"], s["names"], [c["id"] for c in s["cameras"]]),
                         (2, False, {}, ["gate", "lobby"]))
        self.assertEqual(sorted(s["zones"]), ["0"])
        self.assertEqual(v.wait(event("cameras_saved"))["cams"], 2)
        self.assertEqual(v.wait(event("ready"))["cams"], 2)
        v.wait(event("camera", cam=1, state="online"))
        v.wait(result(1))
        self.assertEqual(self.saved(), [{"url": GATE, "id": "gate", "zones": [dict(LEFT, pts=[[0.0, 0.0], [0.5, 0.0],
                                                                                    [0.5, 1.0], [0.0, 1.0]])]},
                                        {"url": LOBBY, "id": "lobby"}])
        after = [c.split()[:3] for c in b.controls(n0)]
        self.assertEqual(after[:4], [["Q"], ["C", "0", GATE], ["C", "1", LOBBY], ["Z", "0", "1"]])
        self.assertNotIn(["V", "0", "1"], after)                # the video subscription ended with the old list
        r = b.session()
        self.assertEqual((r["ok"], r["state"], r["cams"], r["restarts"]), (True, "running", 2, 0))
        until(lambda: b.get(f"/presence?since={t0}&cam=lobby")[1])

        # zones a viewer sets are saved too
        v.raw(json.dumps({"op": "zones", "cam": 1, "zones": [RIGHT]}))
        v.wait(event("zones_set", cam=1))
        until(lambda: self.saved()[1].get("zones") == [dict(RIGHT, pts=[[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]])])

        # the slot no longer holds the camera the page means: nothing is removed
        v.raw(json.dumps({"op": "camera_remove", "cam": 0, "id": "lobby"}))
        self.assertIn("has changed", v.wait(event("error"))["message"])
        self.assertEqual(len(self.saved()), 2)

        # remove the first camera: the second one moves to slot 0 with its zones
        v.raw(json.dumps({"op": "camera_remove", "cam": 0, "id": "gate"}))
        s = v.wait(event("session"))
        self.assertEqual((s["cams"], [c["id"] for c in s["cameras"]], sorted(s["zones"])), (1, ["lobby"], ["0"]))
        self.assertEqual(s["zones"]["0"][0]["id"], 2)
        self.assertEqual(v.wait(event("cameras_saved"))["cams"], 1)
        self.assertEqual(v.wait(event("ready"))["cams"], 1)
        v.wait(result(0))
        self.assertEqual([c.get("id") for c in self.saved()], ["lobby"])

        # remove the last one: nothing runs, and the service is still ready
        v.raw(json.dumps({"op": "camera_remove", "cam": 0}))
        s = v.wait(event("session"))
        self.assertEqual((s["cams"], s["cameras"], s["ready"]), (0, [], False))
        self.assertEqual(v.wait(event("cameras_saved"))["cams"], 0)
        self.assertEqual(self.saved(), [])
        r = b.session()         # (the whole probe is 503 here anyway: this machine has no GPU)
        self.assertEqual((r["ok"], r["state"], r["cams"], r["cameras"]), (True, "idle", 0, []))
        for refused in ({"op": "zones", "cam": 0, "zones": []}, {"op": "camera_remove", "cam": 0}):
            v.raw(json.dumps(refused))
            self.assertIn("no cameras", v.wait(event("error"))["message"])

        # and from nothing: the first camera starts the pipeline
        n = v.mark()
        v.raw(json.dumps({"op": "camera_add", "url": GATE}))
        s = v.wait(event("session"))
        self.assertEqual((s["cams"], s["cameras"][0]["id"]), (1, "0"))
        self.assertEqual(v.got(event("stopped"), n), [])        # nothing was running, so nothing stopped
        v.wait(event("ready"))
        v.wait(result(0))
        self.assertEqual(self.saved(), [{"url": GATE}])
        # what GET /presence had finished before the changes is still there
        ids = {r["CamID"] for r in b.get(f"/presence?since={t0}")[1]}
        self.assertTrue({"gate", "lobby"} <= ids, ids)
        text = json.dumps(v.got(lambda m: isinstance(m, dict)))
        for part in (SECRET, "10.0.0.5", "10.0.0.6", "rtsp"):
            self.assertNotIn(part, text)

    def test_refused_changes_change_nothing(self):
        b = self.bridge([{"id": "gate", "url": GATE}, {"url": LOBBY}], FP_MAX_CAMS="2")
        before = self.saved()
        v = b.viewer()
        v.wait(event("session"))
        v.wait(result(1))
        n0 = len(b.controls())
        v.raw(json.dumps({"op": "camera_add", "url": LOBBY, "id": "third"}))
        self.assertIn("full", v.wait(event("error"))["message"])
        v.raw(json.dumps({"op": "camera_remove", "cam": 2}))
        self.assertIn("0 to 1", v.wait(event("error"))["message"])
        v.raw(json.dumps({"op": "camera_remove"}))
        v.wait(event("error"))
        self.assertEqual(self.saved(), before)
        v.raw(json.dumps({"op": "camera_remove", "cam": 1}))
        v.wait(event("cameras_saved"))
        v.wait(event("ready"))
        n1 = v.mark()
        for bad, part in (({"op": "camera_add"}, "takes the address"),
                          ({"op": "camera_add", "url": 5}, "camera 1"),
                          ({"op": "camera_add", "url": "http://10.0.0.6/x"}, "rtsp://"),
                          ({"op": "camera_add", "url": LOBBY + " x"}, "no blanks"),
                          ({"op": "camera_add", "url": LOBBY, "id": "gate"}, "another camera"),
                          ({"op": "camera_add", "url": LOBBY, "id": 7}, "camera id"),
                          ({"op": "camera_add", "url": LOBBY, "zones": "all"}, "zones")):
            v.raw(json.dumps(bad))
            self.assertIn(part, v.wait(event("error"))["message"], bad)
        self.assertEqual(self.saved(), [{"url": GATE, "id": "gate"}])
        v.wait(result(0))
        self.assertEqual(v.got(event("session"), n1) + v.got(event("stopped"), n1), [])
        self.assertEqual([c for c in b.controls(n0) if c.startswith("C")], ["C 0 " + GATE])
        self.assertEqual(b.session()["state"], "running")

    def test_killed_pipeline_after_a_change(self):
        b = self.bridge([{"id": "gate", "url": GATE}])
        v = b.viewer()
        v.wait(event("session"))
        v.raw(json.dumps({"op": "camera_add", "url": LOBBY, "id": "lobby"}))
        v.wait(event("cameras_saved"))
        v.wait(event("ready"))
        v.wait(result(1))
        with open(b.pidfile) as f:
            pid = int(f.read())
        os.kill(pid, signal.SIGKILL)
        self.assertEqual(v.wait(event("stopped"))["restart_s"], 2)      # it died by itself: the usual wait
        self.assertEqual(v.wait(event("session"))["cams"], 2)
        self.assertEqual(b.session()["state"], "restarting")
        # a change of the list during that wait starts the pipeline at once
        t0 = time.monotonic()
        v.raw(json.dumps({"op": "camera_remove", "cam": 0, "id": "gate"}))
        v.wait(event("cameras_saved"))
        self.assertEqual(v.wait(event("ready"))["cams"], 1)
        self.assertLess(time.monotonic() - t0, 1.5)
        v.wait(result(0))
        r = b.session()
        self.assertEqual((r["state"], r["cams"], r["restarts"], [c["id"] for c in r["cameras"]]),
                         ("running", 1, 0, ["lobby"]))

    def test_no_file_yet(self):
        folder = tempfile.mkdtemp(prefix="fplist")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "cameras.json")
        b = self.bridge(None, FP_CAMERAS=path)
        self.assertEqual(b.get("/readyz")[1]["checks"]["session"]["state"], "idle")
        v = b.viewer()
        s = v.wait(event("session"))
        self.assertEqual((s["standing"], s["editable"], s["cams"]), (True, True, 0))
        self.assertFalse(os.path.exists(path))
        v.raw(json.dumps({"op": "camera_add", "url": GATE, "id": "gate"}))
        v.wait(event("cameras_saved"))
        v.wait(result(0))
        with open(path) as f:
            self.assertEqual(json.load(f), [{"url": GATE, "id": "gate"}])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)          # the address carries a password
        self.assertEqual(os.listdir(folder), ["cameras.json"])          # no half-written file is left

    @unittest.skipIf(os.geteuid() == 0, "root may write anywhere")
    def test_file_that_cannot_be_written(self):
        b = self.bridge([{"id": "gate", "url": GATE}])
        v = b.viewer()
        v.wait(event("session"))
        v.wait(result(0))
        n = v.mark()
        os.chmod(self.file, 0o400)
        os.chmod(b.dir, 0o500)
        self.addCleanup(os.chmod, b.dir, 0o700)
        v.raw(json.dumps({"op": "camera_add", "url": LOBBY}))
        self.assertIn("could not be saved", v.wait(event("error"))["message"])
        v.raw(json.dumps({"op": "zones", "cam": 0, "zones": [LEFT]}))
        v.wait(event("zones_set", cam=0))                               # the zones are in use all the same
        self.assertIn("could not be saved", v.wait(event("error"))["message"])
        v.wait(result(0))
        self.assertEqual(v.got(event("session"), n) + v.got(event("stopped"), n), [])
        self.assertEqual(self.saved(), [{"url": GATE, "id": "gate"}])
        self.assertEqual(b.session()["cams"], 1)

    def test_bad_file_still_ends_the_bridge(self):
        b = Bridge(cameras='[{"url": "%s"' % GATE, env={"FP_CAMERAS_EDIT": "1"}, wait=False)
        try:
            code = b.proc.wait(15)
        finally:
            text = b.close()
        self.assertNotEqual(code, 0)
        self.assertIn("not JSON", text)


class SlowViewer(unittest.TestCase):
    def test_slow_viewer_is_closed_and_holds_nobody_up(self):
        d = tempfile.mkdtemp(prefix="fph264")
        self.addCleanup(shutil.rmtree, d, True)
        make_h264(os.path.join(d, "big.h264"), gops=1, gop=30, size=400_000)       # 12 MB a second
        b = Bridge(cameras=[{"url": LOBBY}], env={"FAKE_H264": os.path.join(d, "big.h264")})
        self.addCleanup(b.close)
        good = b.viewer()
        good.wait(result(0))
        slow = rtsp_session.WS("127.0.0.1", b.port)     # takes the video and never reads from its socket
        self.addCleanup(slow.s.close)
        slow.send({"op": "video", "cam": 0, "on": True})
        until(lambda: "V 0 1" in b.controls())
        t0, mark = time.monotonic(), good.mark()
        until(lambda: "V 0 0" in b.controls(), 60, 0.2)         # closed: its subscription ended with it
        took = time.monotonic() - t0
        rate = len(good.got(result(0), mark)) / took
        self.assertGreater(rate, 24, f"{rate:.1f} results a second reached the other viewer in those {took:.1f} s")
        self.assertIn("did not keep up", b.log())
        self.assertEqual(good.got(binary), [])
        until(lambda: b.pieces() == [])
        self.assertEqual(b.session()["state"], "running")
        good.wait(result(0))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe to make a clip")
class RealVideo(unittest.TestCase):
    def test_pieces_of_a_real_clip_decode(self):
        d = tempfile.mkdtemp(prefix="fph264")
        self.addCleanup(shutil.rmtree, d, True)
        clip = os.path.join(d, "clip.h264")
        made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-t", "3",
                               "-c:v", "libx264", "-g", "15", "-bf", "0", "-pix_fmt", "yuv420p", "-f", "h264", clip],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if made.returncode != 0 or not os.path.getsize(clip):
            self.skipTest("this ffmpeg cannot encode H.264: " + made.stdout.decode(errors="replace")[:200])
        b = Bridge(env={"FAKE_H264": clip})
        self.addCleanup(b.close)
        v = b.viewer()
        v.raw(json.dumps({"op": "start", "sources": [LOBBY]}))
        v.wait(event("ready"))
        v.raw('{"op":"video","cam":0,"on":true}')
        frames = []
        while len(frames) < 75:
            frames += parse_piece(v.wait(binary))[1]
        first = next(i for i, f in enumerate(frames) if f[1])       # a decoder starts at a key frame
        frames = frames[first:]
        with open(os.path.join(d, "got.h264"), "wb") as f:
            f.write(b"".join(data for _, _, data in frames))
        probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                "stream=nb_read_frames,width,height", "-of", "csv=p=0", os.path.join(d, "got.h264")],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(probe.stderr.decode(errors="replace").strip(), "")     # no decoding error
        self.assertEqual(probe.stdout.decode().strip(), f"320,240,{len(frames)}")


class BadCameraFile(unittest.TestCase):
    """A camera list that cannot be used: the bridge ends at once, says why, and does not print an address."""

    def refused(self, cameras, env=None):
        b = Bridge(cameras=cameras, env=env, wait=False)
        try:
            code = b.proc.wait(15)
        finally:
            text = b.close()
        self.assertNotEqual(code, 0, text)
        self.assertIn("FP_CAMERAS", text)
        self.assertNotIn("Traceback", text)
        for part in (SECRET, "10.0.0.5", "/s1"):         # the message may show what an address looks like, not this one
            self.assertNotIn(part, text)
        return text

    def test_not_json(self):
        self.assertIn("not JSON", self.refused('[{"url": "%s"' % GATE))

    def test_address_with_a_blank(self):
        self.assertIn("camera 1", self.refused([{"url": LOBBY}, {"url": GATE + " x", "id": "gate"}]))

    def test_not_rtsp(self):
        self.assertIn("camera 0", self.refused([{"url": GATE.replace("rtsp", "http")}]))

    def test_no_address(self):
        self.refused([{"id": "gate"}])
        self.refused([GATE])
        self.refused({"url": GATE})

    def test_bad_zones(self):
        self.assertIn("zones", self.refused([{"url": GATE, "zones": [{"id": 1, "pts": [[0, 0], [1, 0], ["x", 1]]}]}]))
        self.refused([{"url": GATE, "zones": "all"}])

    def test_bad_id(self):
        self.refused([{"url": GATE, "id": 5}])
        self.assertIn("another camera", self.refused([{"url": GATE, "id": "a"}, {"url": LOBBY, "id": "a"}]))
        self.assertIn("another camera", self.refused([{"url": GATE, "id": "1"}, {"url": LOBBY}]))

    def test_too_many_or_none(self):
        self.assertIn("1 to 16", self.refused([{"url": GATE}] * 17))
        self.assertIn("1 to 2", self.refused([{"url": GATE, "id": str(i)} for i in range(3)], {"FP_MAX_CAMS": "2"}))
        self.refused([])

    def test_missing_file(self):
        self.assertIn("cannot read", self.refused(None, {"FP_CAMERAS": "/nonexistent/cameras.json"}))


def push(v, cam, seq):
    v.raw(struct.pack("<BBHI", cam, 1, 0, seq) + b"\x00\x00\x00\x01\x65\x88", op=2)


class Drawn(unittest.TestCase):
    """The default: FP_VIDEO=drawn. Names, zone names, clips, uploads and a pipeline that cannot draw."""

    @classmethod
    def setUpClass(cls):
        cls.b = Bridge(video=None, env={"FAKE_LEAK": "1", "FP_UPLOAD_MAX_MB": "1"})
        with open(os.path.join(cls.b.dir, "door.mp4"), "wb") as f:
            f.write(b"not a video")
        cls.outside = tempfile.mkdtemp(prefix="fpoutside")      # not in the clips folder
        with open(os.path.join(cls.outside, "x.mp4"), "wb") as f:
            f.write(b"x")
        os.symlink(os.path.join(cls.outside, "x.mp4"), os.path.join(cls.b.dir, "link.mp4"))
        cls.real_dir = os.path.realpath(cls.b.dir)

    @classmethod
    def tearDownClass(cls):
        text = cls.b.close()
        shutil.rmtree(cls.outside, ignore_errors=True)
        assert "Traceback" not in text, text

    def tearDown(self):
        self.b.hang_up()
        until(lambda: self.b.session()["state"] == "idle")
        for u in self.b.uploads():          # every test starts with no upload stored
            os.unlink(os.path.join(self.b.pipes, "uploads", u))

    def start(self, sources):
        v = self.b.viewer()
        v.raw(json.dumps({"op": "start", "sources": sources}))
        return v, v.wait(event("ready"))

    def test_default_is_drawn_for_a_pushed_slot(self):
        v, ready = self.start([None, GATE])
        self.assertEqual(ready["video"], "drawn")
        n0 = len(self.b.controls())
        v.raw('{"op":"video","cam":0,"on":true}')
        on = v.wait(event("video", cam=0))
        self.assertEqual((on["state"], on["drawn"]), ("on", True))
        until(lambda: "V 0 2" in self.b.controls(n0))
        for seq in range(40):
            push(v, 0, seq)
        head, frames = parse_piece(v.wait(binary))
        self.assertEqual((head["cam"], head["codec"]), (0, 0x81))
        self.assertEqual(head["n"], len(frames))
        v.raw('{"op":"video","cam":0,"on":false}')
        self.assertEqual(v.wait(event("video", cam=0, state="off"))["drawn"], True)
        v.raw('{"op":"video","cam":1,"on":true}')            # an IP camera too
        self.assertEqual(v.wait(event("video", cam=1))["state"], "on")
        self.assertEqual(parse_piece(v.wait(binary))[0]["codec"], 0x81)
        self.assertEqual([c for c in self.b.controls(n0) if c.startswith("V")], ["V 0 2", "V 0 0", "V 1 2"])
        until(lambda: not [f for f in self.b.pieces() if f.endswith(".fpv") and ".d" not in os.path.basename(f)])

    def test_names_reach_the_pipeline(self):
        v, _ = self.start([GATE])
        n0 = len(self.b.controls())
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 1, "label": 7, "name": "Zo\u00eb"}))
        v.wait(event("enrolled", label=7))
        b64 = base64.b64encode("Zo\u00eb".encode()).decode()
        until(lambda: f"N 7 {b64}" in self.b.controls(n0))
        v.raw(json.dumps({"op": "enroll", "cam": 0, "track": 2, "label": 8}))      # no name: no N line
        v.wait(event("enrolled", label=8))
        v.raw('{"op":"forget","label":7}')
        until(lambda: "N 7 -" in self.b.controls(n0))
        self.assertEqual([c for c in self.b.controls(n0) if c.startswith("N")], [f"N 7 {b64}", "N 7 -"])
        self.assertNotIn("Zo\u00eb", self.b.log())

    def test_clip_is_resolved_and_its_path_stays_here(self):
        v, _ = self.start([{"clip": "door.mp4", "id": "door"}, None])
        path = os.path.join(self.real_dir, "door.mp4")
        until(lambda: f"C 0 {path}" in self.b.controls())
        v.wait(event("camera", cam=0, state="online"))
        v.wait(result(0))
        self.assertEqual([m["detail"] for m in v.got(event("camera", state="connecting"))], ["(file)"])   # FAKE_LEAK
        time.sleep(0.3)
        everything = json.dumps([m if isinstance(m, dict) else "bin" for m in v.msgs])
        self.assertNotIn("fpbridge", everything)
        self.assertNotIn(self.real_dir, everything)
        s = self.b.session()
        self.assertEqual([(c["id"], c["state"]) for c in s["cameras"]], [("door", "online")])
        self.assertNotIn("fpbridge", json.dumps(self.b.get("/readyz")[1]["checks"]["session"]))
        push(v, 0, 9999)                                       # a pushed frame for the file slot is ignored
        push(v, 1, 9999)
        self.assertEqual(v.wait(result(1))["seq"], 9999)
        self.assertEqual([m for m in v.got(result(0)) if m["seq"] == 9999], [])
        # the slot can be changed to another clip or detached
        v.raw(json.dumps({"op": "camera", "cam": 1, "clip": "door.mp4"}))
        until(lambda: f"C 1 {path}" in self.b.controls())
        v.raw(json.dumps({"op": "camera", "cam": 1, "url": None}))
        until(lambda: "C 1 -" in self.b.controls())

    def test_bad_clips_are_refused(self):
        v = self.b.viewer()
        n0 = len(self.b.controls())
        for bad in ("../outside/x.mp4", "a/b.mp4", "/etc/passwd", "nosuch.mp4", "door.txt", "link.mp4", "", 5,
                    "door.mp4\nC 0 x", ".mp4"):
            n0 = v.mark()
            v.raw(json.dumps({"op": "start", "sources": [{"clip": bad}]}))
            err = v.wait(event("error"))
            self.assertNotIn("fpbridge", err["message"], bad)
            self.assertEqual(v.got(event("ready"), n0), [], bad)
        v.raw(json.dumps({"op": "start", "sources": [{"clip": "door.mp4", "url": LOBBY}]}))
        self.assertIn("one of", v.wait(event("error"))["message"])
        self.assertEqual([c for c in self.b.controls(n0) if c.startswith("C ")], [])
        v.raw(json.dumps({"op": "start", "sources": [None]}))
        v.wait(event("ready"))
        v.raw(json.dumps({"op": "camera", "cam": 0, "clip": "../x.mp4"}))
        self.assertEqual(v.wait(event("camera", state="rejected"))["cam"], 0)
        v.raw(json.dumps({"op": "camera", "cam": 0, "upload": "0" * 32 + ".mp4"}))
        r = v.wait(event("camera", state="rejected"))
        self.assertNotIn("fpbridge", r["detail"])

    def test_upload_then_start_with_it(self):
        status, a = self.b.upload(b"video bytes" * 100, "My Clip.MOV")
        self.assertEqual(status, 200)
        self.assertRegex(a["upload"], r"^[0-9a-f]{32}\.mov$")
        self.assertEqual((a["bytes"], self.b.uploads()), (1100, [a["upload"]]))
        self.assertEqual(oct(os.stat(os.path.join(self.b.pipes, "uploads")).st_mode & 0o777), "0o700")
        self.assertEqual(self.b.upload(b"x")[1]["upload"][-4:], ".mp4")              # no name: mp4
        v, _ = self.start([{"upload": a["upload"], "id": "up"}])
        path = os.path.join(self.real_dir, "pipes", "uploads", a["upload"])
        until(lambda: f"C 0 {path}" in self.b.controls())
        v.wait(event("camera", cam=0, state="online"))
        v.wait(result(0))
        self.assertNotIn("fpbridge", json.dumps([m for m in v.msgs if isinstance(m, dict)]))
        v.raw('{"op":"stop"}')
        v.wait(event("stopped", code=0))
        until(lambda: a["upload"] not in self.b.uploads())                           # deleted with the session
        # and with the client going away
        _, c = self.b.upload(b"abc")
        v, _ = self.start([{"upload": c["upload"]}])
        self.assertIn(c["upload"], self.b.uploads())
        self.b.hang_up()
        until(lambda: c["upload"] not in self.b.uploads())

    def test_config(self):
        status, c = self.b.get("/config")
        self.assertEqual((status, c), (200, {"video": "drawn", "uploads": True, "upload_max_mb": 1, "standing": False}))

    def test_upload_refused(self):
        self.assertEqual(self.b.upload(b"abc", header=False)[0], 403)
        self.assertEqual(self.b.upload(b"abc", name="x.exe")[0], 415)
        self.assertEqual(self.b.upload(b"abc", name="noext")[0], 415)
        self.assertEqual(self.b.upload(b"abc", name="a.MKV")[0], 200)
        self.assertEqual(self.b.upload(b"", name="a.mp4")[0], 400)
        self.assertEqual(self.b.upload(b"abc", length=False)[0], 411)
        with socket.create_connection(("127.0.0.1", self.b.port), timeout=10) as sock:    # 2 MB announced, none sent
            sock.sendall(f"POST /upload HTTP/1.1\r\nHost: x\r\nX-FP-Upload: 1\r\nContent-Length: {2 << 20}\r\n\r\n".encode())
            self.assertIn(b" 413 ", sock.recv(4096).split(b"\r\n")[0])
        self.assertEqual(self.b.upload(b"x" * (1 << 20))[0], 200)                  # exactly the limit
        # a body that ends early leaves nothing behind
        before = self.b.uploads()
        with socket.create_connection(("127.0.0.1", self.b.port), timeout=10) as sock:
            sock.sendall(b"POST /upload HTTP/1.1\r\nHost: x\r\nX-FP-Upload: 1\r\nContent-Length: 1000\r\n\r\nshort")
        time.sleep(0.5)
        self.assertEqual(self.b.uploads(), before)
        # nothing else can be posted
        c = http.client.HTTPConnection("127.0.0.1", self.b.port, timeout=10)
        c.request("POST", "/clips", b"")
        self.assertEqual(c.getresponse().status, 404)
        c.close()

    def test_eight_uploads_at_most(self):
        bridge_ids = []
        for k in range(9):
            status, a = self.b.upload(b"v%d" % k)
            self.assertEqual(status, 200)
            bridge_ids.append(a["upload"])
            time.sleep(0.01)
        left = self.b.uploads()
        self.assertEqual(len(left), 8)
        self.assertIn(bridge_ids[-1], left)
        self.assertNotIn(bridge_ids[0], left)

    def test_all_uploads_in_use(self):
        ids = []
        for k in range(8):
            ids.append(self.b.upload(b"v%d" % k)[1]["upload"])
        self.assertEqual(len(self.b.uploads()), 8)
        v, _ = self.start([{"upload": u} for u in ids])
        status, r = self.b.upload(b"one more")
        self.assertEqual(status, 409)
        self.assertEqual(len(self.b.uploads()), 8)
        v.raw('{"op":"stop"}')
        v.wait(event("stopped", code=0))
        until(lambda: self.b.uploads() == [])
        self.assertEqual(self.b.upload(b"now it fits")[0], 200)


class VideoFails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = Bridge(video=None, env={"FAKE_VIDEO_FAIL": "1"})

    @classmethod
    def tearDownClass(cls):
        cls.b.close()

    def test_video_failed_ends_the_subscription(self):
        v = self.b.viewer()
        v.raw(json.dumps({"op": "start", "sources": [None]}))
        v.wait(event("ready"))
        v.raw('{"op":"video","cam":0,"on":true}')
        self.assertEqual(v.wait(event("video", cam=0))["state"], "on")
        off = v.wait(event("video", cam=0, state="off"))
        self.assertEqual((off["drawn"], off["detail"]), (True, "the encoder could not be opened"))
        time.sleep(0.3)
        self.assertEqual(v.got(event("video_failed")), [])                          # the pipeline's line is not passed on
        v.raw('{"op":"video","cam":0,"on":true}')
        r = v.wait(event("video", cam=0))
        self.assertEqual((r["state"], r["detail"]), ("rejected", "the encoder could not be opened"))
        v.raw('{"op":"stop"}')
        v.wait(event("stopped", code=0))


class NoUploadsWhenStanding(unittest.TestCase):
    def test_upload_is_409_and_files_are_refused(self):
        b = Bridge(cameras=[{"url": GATE}], video=None)
        try:
            status, r = b.upload(b"abc")
            self.assertEqual(status, 409)
            self.assertEqual(b.upload(b"abc", header=False)[0], 403)
            self.assertEqual(b.uploads(), [])
            self.assertEqual(b.get("/config")[1], {"video": "drawn", "uploads": False, "upload_max_mb": 512,
                                                   "standing": True})
        finally:
            b.close()

    def test_camera_list_takes_rtsp_only(self):
        with self.assertRaises(ValueError) as e:
            check_cameras([{"url": GATE}, {"clip": "door.mp4"}])
        self.assertIn("rtsp://", str(e.exception))
        self.assertIn("camera 1", str(e.exception))
        self.assertNotIn(SECRET, str(e.exception))


class Search(unittest.TestCase):
    """GET /search/people/...: passed on to the person search at FP_SEARCH. Here that is a stand-in which answers
    with what it was asked."""

    @classmethod
    def setUpClass(cls):
        cls.asked = asked = []

        class PersonSearch(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                asked.append((self.path, self.headers.get("Host")))
                status = {"/people/nobody": 404, "/people/two": 409}.get(self.path.split("?")[0], 200)
                body = b"<html>" if self.path == "/people/broken" else json.dumps({"asked": self.path}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.search = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PersonSearch)
        threading.Thread(target=cls.search.serve_forever, daemon=True).start()
        cls.there = f"127.0.0.1:{cls.search.server_port}"
        cls.b = Bridge(env={"FP_SEARCH": f"http://{cls.there}/"})

    @classmethod
    def tearDownClass(cls):
        cls.b.close()
        cls.search.shutdown()
        cls.search.server_close()

    def test_passed_on_as_it_came_and_answered_as_the_search_answered(self):
        asked = "/people/Asha%20Rao?day=2026-12-05&x=1"
        self.assertEqual(self.b.get("/search" + asked), (200, {"asked": asked}))
        self.assertEqual(self.asked[-1], (asked, self.there))       # the search answers its own address only
        self.assertEqual(self.b.get("/search/people/nobody"), (404, {"asked": "/people/nobody"}))
        self.assertEqual(self.b.get("/search/people/two"), (409, {"asked": "/people/two"}))

    def test_only_a_person_search_is_passed_on(self):
        before = len(self.asked)
        for path in ("/search/people/", "/search/people/a/b", "/search/other", "/search/people/a?day=<x>",
                     "/search//evil.example/people/a", "/search/people/a%2F..%2Fb/c"):
            with self.subTest(path=path):
                self.assertEqual(self.b.get(path), (400, {"error": "invalid_search"}))
        self.assertEqual(len(self.asked), before)

    def test_unavailable(self):
        gone = {"error": "search_unavailable"}
        self.assertEqual(self.b.get("/search/people/broken"), (503, gone))     # an answer that is not JSON
        for env in ({}, {"FP_SEARCH": f"http://127.0.0.1:{free_port()}"}):        # not set; nothing listens there
            b = Bridge(env=env)
            try:
                self.assertEqual(b.get("/search/people/E1"), (503, gone))
                self.assertNotIn("E1", b.log())
            finally:
                b.close()

    def test_an_address_with_a_path_is_refused_at_start(self):
        b = Bridge(env={"FP_SEARCH": "http://127.0.0.1:8766/people"}, wait=False)
        try:
            self.assertNotEqual(b.proc.wait(15), 0)
            self.assertIn("FP_SEARCH", b.log())
        finally:
            b.close()


class Parts(unittest.TestCase):
    """Parts of bridge.py on their own."""

    def client(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return Client(WS(a.makefile("rb"), a)), b

    def test_full_queue_closes_the_client(self):
        c, peer = self.client()             # the peer never reads
        piece = bytes(1 << 20)
        for _ in range(200):
            c.send_binary(piece)
            if c.closed:
                break
        self.assertTrue(c.closed and c.slow)
        self.assertLessEqual(c.bytes, 0)
        c2, peer2 = self.client()
        for i in range(SENDQ_MSGS + 50):     # small messages: the count is the limit
            c2.send("x" * 4096)
        self.assertTrue(c2.closed and c2.slow)

    def test_client_that_reads_gets_everything_in_order(self):
        c, peer = self.client()
        got = bytearray()

        def read():
            while True:
                d = peer.recv(1 << 16)
                if not d:
                    return
                got.extend(d)

        t = threading.Thread(target=read, daemon=True)
        t.start()
        c.send("first")
        c.send_binary(b"\x00\x01" * 40000)
        c.send("last")
        until(lambda: got.endswith(b"\x81\x04last"))
        self.assertFalse(c.closed)
        self.assertTrue(got.startswith(b"\x81\x05first\x82\x7f" + struct.pack(">Q", 80000) + b"\x00\x01"))
        c.close()
        t.join(5)
        self.assertFalse(t.is_alive())      # closing the client shut the connection

    def test_video_piece_is_read_only_inside_the_pipes_folder(self):
        d = tempfile.mkdtemp(prefix="fppipes")
        self.addCleanup(shutil.rmtree, d, True)
        pipes, outside = os.path.join(d, "pipes"), os.path.join(d, "outside.fpv")
        os.makedirs(os.path.join(pipes, "sub"))
        old = video.PIPES, video.VIDEO_MAX, video.log
        self.addCleanup(lambda: setattr(video, "PIPES", old[0]) or setattr(video, "VIDEO_MAX", old[1])
                        or setattr(video, "log", old[2]))
        video.PIPES, video.VIDEO_MAX, video.log = pipes, 1000, lambda *a: None
        got = []

        class Taker:
            def send_binary(self, data):
                got.append(data)

        s = Session(2, None)         # not started: only its handling of a video line is used
        s.video[0] = {Taker()}

        def piece(path, cam=0):
            s._video_piece(json.dumps({"event": "video", "cam": cam, "file": path, "seq": 0, "n": 1, "key": 1}))
            sent, got[:] = list(got), []
            return sent

        def write(path, data=b"FPV1 and the rest"):
            with open(path, "wb") as f:
                f.write(data)
            return path

        inside = os.path.join(pipes, "cam0.0.fpv")
        self.assertEqual(piece(write(inside)), [b"FPV1 and the rest"])         # sent as it is, then deleted
        self.assertFalse(os.path.exists(inside))
        self.assertEqual(piece(write(inside), cam=1), [])                       # nobody takes camera 1: only deleted
        self.assertFalse(os.path.exists(inside))
        self.assertEqual(piece(write(inside, bytes(1000))), [])                 # too large: only deleted
        self.assertFalse(os.path.exists(inside))
        self.assertEqual(piece(write(inside, bytes(999))), [bytes(999)])
        self.assertEqual(piece(inside), [])                                     # gone already: nothing happens
        write(outside)
        os.symlink(outside, os.path.join(pipes, "link.fpv"))
        os.mkfifo(os.path.join(pipes, "cam0.h264"))
        for path in (outside, os.path.join(pipes, "..", "outside.fpv"), os.path.join(pipes, "link.fpv"),
                     os.path.join(pipes, "cam0.h264"), os.path.join(pipes, "sub"), pipes, "outside.fpv", "", 5, None):
            self.assertEqual(piece(path), [], path)                             # not read, and not deleted
        self.assertEqual(sorted(os.listdir(pipes)), ["cam0.h264", "link.fpv", "sub"])
        with open(outside, "rb") as f:
            self.assertEqual(f.read(), b"FPV1 and the rest")
        s._video_piece('{"event":"video"}')
        s._video_piece('{"event":"video","cam":"0","file":"%s"}' % write(inside))
        self.assertTrue(os.path.exists(inside))
        self.assertEqual(got, [])

    def test_camera_list_is_written_as_it_is_read(self):
        folder = tempfile.mkdtemp(prefix="fplist")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "cameras.json")
        cams = check_cameras([{"url": GATE, "id": "gate", "zones": [LEFT, RIGHT]}, {"url": LOBBY}])
        save_cameras(path, cams)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with open(path) as f:
            text = f.read()
        self.assertEqual(text.count("\n"), 4)                   # one camera per line, between the brackets
        self.assertEqual(check_cameras(json.loads(text)), cams)
        os.chmod(path, 0o640)                                   # the owner chose who may read it: that stays
        save_cameras(path, cams[:1])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        save_cameras(path, [])
        with open(path) as f:
            self.assertEqual(json.load(f), [])
        self.assertEqual(os.listdir(folder), ["cameras.json"])
        with self.assertRaises(ValueError) as e:
            check_cameras([{"url": LOBBY}, {"url": GATE + " x"}])
        self.assertIn("camera 1", str(e.exception))
        self.assertNotIn(SECRET, str(e.exception))

    def test_rtsp_password_with_at_is_encoded_once(self):
        raw = "rtsp://cctv1:pass@word@192.168.31.21:554/Streaming/Channels/101"
        encoded = "rtsp://cctv1:pass%40word@192.168.31.21:554/Streaming/Channels/101"
        self.assertEqual(check_cameras([{"url": raw}])[0]["url"], encoded)
        self.assertEqual(check_cameras([{"url": encoded}])[0]["url"], encoded)

    def test_zone_defs(self):
        self.assertEqual(zone_defs([{"id": 3, "name": " A ", "pts": [[-1, 0], [2, 0.123456789], [1, 1]]},
                                           {"id": 4, "pts": [[0, 0], [1, 1]]}]),
                         [{"id": 3, "pts": [[0.0, 0.0], [1.0, 0.12346], [1.0, 1.0]], "name": "A"}])
        self.assertEqual(zone_defs([]), [])
        for bad in (None, {}, "x", [1], [{"id": True, "pts": [[0, 0], [1, 0], [1, 1]]}],
                    [{"id": 1, "pts": [[0, 0], [1, 0], [float("inf"), 1]]}],
                    [{"id": 1, "pts": [[0, 0], [1, 0], [10 ** 400, 1]]}]):
            with self.assertRaises(ValueError):
                zone_defs(bad)
        line = zones_line({"cam": 2, "zones": zone_defs([LEFT])})
        self.assertEqual(line, zones_line({"cam": 2, "zones": [LEFT]}))     # the same line as before

    def test_no_address(self):
        self.assertEqual(no_address(f'cannot open {GATE}: refused, "rtsps://a:b@h/x" too'),
                         'cannot open rtsp://(address hidden) refused, "rtsp://(address hidden)" too')
        self.assertEqual(no_address("nothing to hide"), "nothing to hide")


if __name__ == "__main__":
    unittest.main(verbosity=2)
