#!/usr/bin/env python3
"""A stand-in for `fastpipe --live`, to test bridge.py on a machine with no GPU (standard library only).

It takes the command line bridge.py builds (it reads --counts, --live and --live-video and ignores the rest), prints
the same `ready` event, reads the same control lines on its input and prints lines of the same shape:

  C <cam> <address>   a `camera` event `online` (1280x720, 30 fps, h264), then a result line for that camera 30 times
                      a second: two faces, track 1 moving left to right and back, track 2 the other way. The address
                      is the rest of the line. One without "://" is a path to a video file: it is treated the same
                      (the file is not opened)
  C <cam> -           a `camera` event `offline` with detail `detached`; the camera's result lines stop
  Z <cam> ...         the camera's zones, then a `zones` event. A face is in the zone that holds the centre of its
                      box (the later zone where two overlap), else in zone 0
  E <cam> <t> <l>     `enrolled` when the camera is online and <t> is one of its tracks (1 or 2): that track carries
                      label <l> from then on. Otherwise `enroll_failed` 0.2 s later. The event carries what was
                      stored, as the real one's does: "emb" (1024 bytes, Base64) and "img" (112 x 112 RGB, Base64).
                      They are made from the camera and track numbers, so every run gives a face the same ones
  G <l> <row>         gallery row <l> is this face (Base64 of 1024 bytes), then a `face` event. A track whose own
                      face it is carries label <l>, as if the real one had matched it
  G <l> -             gallery row <l> is empty again
  V <cam> <0|1|2>     the video relay: while on, about a second of the camera's video goes to
                      <--live-video>/cam<cam>.<k>.fpv, followed by a `video` event that names the file. Mode 2 is the
                      video with the boxes drawn in: files cam<cam>.d<k>.fpv, codec byte 0x81, `"drawn":1` in the event.
                      It works for every camera. For one that takes pushed frames, each pushed frame adds the canned
                      frame of its number (below) to the piece, and a piece is written when it is a second old.
                      With FAKE_VIDEO_FAIL set, mode 2 is answered with a `video_failed` event instead
  N <label> <b64|->   a name for a face, kept (and written to FAKE_CTL_LOG with every other line); `-` removes it. No answer
  ZN <cam> <z> <b64>  the name of a zone, kept. No answer
  Q                   exit with code 0 (so does the end of its input)

Frames pushed into a camera's pipe (`FPAU` records) are answered with a result line of the same frame number.

A video piece holds the frames of the result lines whose numbers it lists. With FAKE_H264=<raw H.264 file, Annex B>
the frames are cut from that file, in order and in a loop (frame number n is the file's frame n modulo its length);
without it they are placeholder bytes with a key frame every 30.

Environment, all optional:
  FAKE_H264            see above
  FAKE_READY_DELAY_S   wait this long before `ready` (default 0.05; the real one loads its models for about 6 s)
  FAKE_EXIT_AFTER_S    exit by itself this long after `ready`, with code FAKE_EXIT_CODE (default 3)
  FAKE_PID_FILE        write the process id here, for a test that kills it
  FAKE_CTL_LOG         append every control line received to this file
  FAKE_LEAK=1          name each camera's address on stderr and in a `connecting` event, like a careless library
  FAKE_VIDEO_FAIL      answer `V <cam> 2` with {"event":"video_failed","cam":..,"detail":..}: the value is the detail
                       ("1" gives a plain text)
  FAKE_OLD_ENROLL=1    leave "emb" and "img" out of `enrolled`, like a fastpipe built before faces were kept
"""
import base64
import functools
import hashlib
import json
import os
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1280, 720, 30
out_lock = threading.Lock()
lock = threading.Lock()         # the cameras' state
EMB_BYTES, FACE = 1024, 112
gallery = {}                    # label -> its row, in the order they were stored (guarded by lock)
names = {}                      # label -> the name N gave it
zone_names = {}                 # (cam, zone id) -> the name ZN gave it


@functools.lru_cache(maxsize=None)
def face_row(cam, track):
    """The embedding of one track's face: the same bytes in every run."""
    return hashlib.shake_256(f"face {cam} {track}".encode()).digest(EMB_BYTES)


def face_picture(cam, track):
    return hashlib.shake_256(f"picture {cam} {track}".encode()).digest(FACE * FACE * 3)


def label_of(cam, track):
    """The gallery row that holds this track's face, the one stored last if there are several, or -1. The caller
    holds lock."""
    row = face_row(cam, track)
    for label in reversed(list(gallery)):
        if gallery[label] == row:
            return label
    return -1


def put(line):
    try:
        with out_lock:
            sys.stdout.buffer.write(line.encode() + b"\n")
            sys.stdout.buffer.flush()
    except (OSError, ValueError):
        os._exit(0)             # the bridge went away


def event(**kv):
    put(json.dumps(kv, separators=(",", ":")))


class Cam:
    def __init__(self, i):
        self.i = i
        self.online = False
        self.seq = 0            # number of the next frame; carries on when the camera comes back
        self.zones = []         # [(id, [(x, y), ...])]
        self.relay = 0          # 0 off, 1 the camera's own video, 2 drawn
        self.piece = []         # [(frame number, key frame, bytes)]
        self.piece_t = 0.0
        self.piece_m = 0.0      # the same, monotonic
        self.piece_no = 0


def inside(pts, x, y):
    """Even-odd rule, as the pipeline fills its zone mask."""
    hit = False
    for k in range(len(pts)):
        (xi, yi), (xj, yj) = pts[k], pts[k - 1]
        if (yi > y) != (yj > y) and x < xi + (y - yi) * (xj - xi) / (yj - yi):
            hit = not hit
    return hit


def boxes(cam, seq):
    """The two faces of one frame: [x1, y1, x2, y2, track, recognised, label, zone, score]."""
    t = seq / FPS
    out = []
    for track, cx, cy, w, h in ((1, 140 + 1000 * (1 - abs(t / 8 % 2 - 1)), 250.0, 90, 110),
                                (2, 1140 - 1000 * (1 - abs(t / 11 % 2 - 1)), 470.0, 70, 90)):
        zone = 0
        for zid, pts in cam.zones:
            if inside(pts, cx / W, cy / H):
                zone = zid
        label = label_of(cam.i, track)
        out.append("[%.1f,%.1f,%.1f,%.1f,%d,%d,%d,%d,%.2f]" % (
            cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, track, 1 if seq >= 15 else 0, label, zone,
            0.0 if seq < 15 else 0.71 if label >= 0 else 0.22))
    return out


def result(cam, seq):
    put('{"cam":%d,"seq":%d,"ms":%.1f,"det":%d,"b":[%s]}' % (cam.i, seq, 18.0 + seq % 7, 1 if seq % 3 == 0 else 0,
                                                              ",".join(boxes(cam, seq))))


def load_frames(path):
    """[(key frame, bytes)] for every frame of a raw H.264 file."""
    sys.path.insert(0, HERE)
    from rtsp_server import access_units, nal_units
    with open(path, "rb") as f:
        units = nal_units(f.read())
    return [(any(u[0] & 0x1F == 5 for u in au), b"".join(b"\x00\x00\x00\x01" + u for u in au))
            for au in access_units(units)]


def flush_piece(cam, vdir):
    """Write the frames gathered so far as one piece, in the pipeline's format, and name the file in a video event."""
    piece, cam.piece = cam.piece, []
    if not piece:
        return
    head = b"FPV1" + struct.pack("<BBHHHId", cam.i, 0x81 if cam.relay == 2 else 1, len(piece), W, H, FPS * 1000, cam.piece_t)
    for seq, key, data in piece:
        head += struct.pack("<QIB3x", seq, len(data), 1 if key else 0)
    drawn = cam.relay == 2
    path = f"{vdir}/cam{cam.i}.{'d' if drawn else ''}{cam.piece_no}.fpv"
    cam.piece_no += 1
    with open(path + ".tmp", "wb") as f:        # under another name first: a reader never sees half a file
        f.write(head + b"".join(d for _, _, d in piece))
    os.rename(path + ".tmp", path)
    extra = {"drawn": 1} if drawn else {}
    event(event="video", cam=cam.i, file=path, seq=piece[0][0], n=len(piece), key=1 if piece[0][1] else 0,
          bytes=len(head) + sum(len(d) for _, _, d in piece), **extra)


def canned(seq, frames):
    """(key frame, bytes) of frame number `seq`."""
    if frames:
        return frames[seq % len(frames)]
    key = seq % 30 == 0
    return key, b"\x00\x00\x00\x01" + (b"\x65\x88" if key else b"\x41\x9a") + struct.pack("<Q", seq) * 8


def add_to_piece(cam, vdir, seq, key, data):
    """One frame into the camera's piece; the caller holds lock."""
    if len(cam.piece) >= 30 or (key and len(cam.piece) >= 15):
        flush_piece(cam, vdir)      # a piece starts at a key frame when one comes in time
    if not cam.piece:
        cam.piece_t = time.time()
        cam.piece_m = time.monotonic()
    cam.piece.append((seq, key, data))


def ticker(cams, vdir, frames):
    """30 times a second: one frame of every online camera."""
    t0, k = time.monotonic(), 0
    while True:
        with lock:
            for cam in cams:
                if not cam.online:
                    continue
                seq = cam.seq
                cam.seq += 1
                result(cam, seq)
                if cam.relay and vdir:
                    key, data = canned(seq, frames)
                    add_to_piece(cam, vdir, seq, key, data)
        k += 1
        wait = t0 + k / FPS - time.monotonic()
        if wait > 0:
            time.sleep(wait)


def pipes(cams, live, vdir, frames):
    """Read the camera pipes and answer every pushed frame (`FPAU`, u32 bytes, u64 frame number, the frame)."""
    fds, bufs = {}, {}
    for cam in cams:
        try:
            fds[cam.i] = os.open(live.replace("{r}", str(cam.i)), os.O_RDONLY | os.O_NONBLOCK)
            bufs[cam.i] = b""
        except OSError:
            pass
    while fds:
        for i, fd in fds.items():
            try:
                data = os.read(fd, 1 << 16)
            except BlockingIOError:
                continue
            except OSError:
                data = b""
            buf = bufs[i] + data
            while len(buf) >= 16 and buf[:4] == b"FPAU":
                n, seq = struct.unpack_from("<IQ", buf, 4)
                if len(buf) < 16 + n:
                    break
                buf = buf[16 + n:]
                with lock:
                    if not cams[i].online:          # a network camera's pipe is not read
                        result(cams[i], seq)
                        if cams[i].relay == 2 and vdir:     # drawn video of a pushed camera: canned frames
                            add_to_piece(cams[i], vdir, seq, *canned(seq, frames))
            bufs[i] = buf
        with lock:
            for cam in cams:
                if cam.piece and not cam.online and time.monotonic() - cam.piece_m >= 1.0:
                    flush_piece(cam, vdir)
        time.sleep(0.01)


def main(argv):
    opt = {}
    it = iter(argv)
    for a in it:
        if a.startswith("--"):
            opt[a[2:]] = next(it, "")
    n = int(opt.get("counts", "1").split(",")[0])
    vdir = opt.get("live-video", "")
    env = os.environ.get
    if env("FAKE_PID_FILE"):
        with open(env("FAKE_PID_FILE"), "w") as f:
            f.write(str(os.getpid()))
    frames = load_frames(env("FAKE_H264")) if env("FAKE_H264") else None
    cams = [Cam(i) for i in range(n)]
    print(f"[fake] fastpipe stand-in, {n} camera(s)", file=sys.stderr, flush=True)
    time.sleep(float(env("FAKE_READY_DELAY_S", "0.05")))
    if "live" in opt:
        threading.Thread(target=pipes, args=(cams, opt["live"], vdir, frames), daemon=True).start()
    event(event="ready", cams=n, w=W, h=H, fps=FPS, detect_fps=10)
    threading.Thread(target=ticker, args=(cams, vdir, frames), daemon=True).start()
    if env("FAKE_EXIT_AFTER_S"):
        threading.Timer(float(env("FAKE_EXIT_AFTER_S")), lambda: os._exit(int(env("FAKE_EXIT_CODE", "3")))).start()
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if env("FAKE_CTL_LOG"):
            with open(env("FAKE_CTL_LOG"), "a") as f:
                f.write(line + "\n")
        w = line.split()
        if not w:
            continue
        if w[0] == "Q":
            break
        if w[0] == "G":
            try:
                label = int(w[1])
                row = None if w[2] == "-" else base64.b64decode(w[2], validate=True)
                ok = 0 <= label < 300 and (row is None or len(row) == EMB_BYTES)
            except (IndexError, ValueError):
                label, row, ok = -1, None, False
            if ok:
                with lock:
                    gallery.pop(label, None)
                    if row is not None:
                        gallery[label] = row
            event(event="face", label=label, ok=ok, empty=len(w) > 2 and w[2] == "-")
            continue
        if w[0] == "N" and len(w) > 2:
            try:
                label = int(w[1])
                with lock:
                    if w[2] == "-":
                        names.pop(label, None)
                    else:
                        names[label] = base64.b64decode(w[2], validate=True).decode()
            except (ValueError, UnicodeDecodeError):
                pass
            continue
        if w[0] == "ZN" and len(w) > 3:
            try:
                with lock:
                    zone_names[(int(w[1]), int(w[2]))] = base64.b64decode(w[3], validate=True).decode()
            except (ValueError, UnicodeDecodeError):
                pass
            continue
        try:
            cam = cams[int(w[1])]
        except (IndexError, ValueError):
            if w[0] == "Z":                         # the real one answers this too
                event(event="zones", cam=int(w[1]) if len(w) > 1 and w[1].lstrip("-").isdigit() else -1, count=0)
            continue
        if w[0] == "C" and len(w) > 2:
            rest = line.split(None, 2)[2]           # an address or a path: the rest of the line
            with lock:
                cam.online = rest != "-"
                cam.relay = cam.relay if cam.online else 0
                cam.piece = []
            if rest == "-":
                event(event="camera", cam=cam.i, state="offline", w=0, h=0, fps=0.0, codec="", detail="detached")
                continue
            if env("FAKE_LEAK"):
                print(f"[fake] opening {rest}", file=sys.stderr, flush=True)
                event(event="camera", cam=cam.i, state="connecting", w=0, h=0, fps=0.0, codec="", detail=rest)
            event(event="camera", cam=cam.i, state="online", w=W, h=H, fps=float(FPS), codec="h264", detail="")
        elif w[0] == "Z":
            zones, k = [], 3
            try:
                for _ in range(int(w[2])):
                    zid, npts = int(w[k]), int(w[k + 1])
                    v = [float(x) for x in w[k + 2:k + 2 + 2 * npts]]
                    if len(v) != 2 * npts:
                        break
                    zones.append((zid, list(zip(v[0::2], v[1::2]))))
                    k += 2 + 2 * npts
            except (IndexError, ValueError):
                pass
            with lock:
                cam.zones = zones
            event(event="zones", cam=cam.i, count=len(zones))
        elif w[0] == "E" and len(w) > 3:
            track, label = int(w[2]), int(w[3])
            with lock:
                ok = cam.online and track in (1, 2)
                if ok:
                    gallery.pop(label, None)
                    gallery[label] = face_row(cam.i, track)
            if ok and env("FAKE_OLD_ENROLL"):
                event(event="enrolled", cam=cam.i, track=track, label=label)
            elif ok:
                event(event="enrolled", cam=cam.i, track=track, label=label, img_w=FACE, img_h=FACE,
                      emb=base64.b64encode(face_row(cam.i, track)).decode(),
                      img=base64.b64encode(face_picture(cam.i, track)).decode())
            else:
                threading.Timer(0.2, event, kwargs=dict(event="enroll_failed", cam=cam.i, track=track,
                                                        label=label)).start()
        elif w[0] == "V" and len(w) > 2:
            mode = int(w[2]) if w[2] in ("0", "1", "2") else 0
            if mode == 2 and env("FAKE_VIDEO_FAIL"):
                detail = "the encoder could not be opened" if env("FAKE_VIDEO_FAIL") == "1" else env("FAKE_VIDEO_FAIL")
                event(event="video_failed", cam=cam.i, detail=detail)
                continue
            with lock:
                cam.relay = mode if vdir else 0
                cam.piece = []
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])
