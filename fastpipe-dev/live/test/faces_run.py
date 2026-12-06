#!/usr/bin/env python3
"""Check on a GPU that a face outlasts the pipeline: name one, stop everything, start again, and see the same person
named again without naming anybody (needs psycopg 3 and the tables of fastpipe-dev/recorder).

usage: faces_run.py --db postgresql://... --cam rtsp://... [--key SECRET] [--name E1001] [--label 0] [--port 8791]
                    [--window 12]
       FP_BIN, FP_ENGINES and FP_REC are passed on to bridge.py as they are set here.

What it does, with the real fastpipe behind bridge.py (which it starts itself, on the loopback address, with the one
camera as the standing session):

  1  names a face of the camera (the one seen most over 6 s) and counts how many of the next results carry the name
  2  reads the row back from the database: encrypted in the table, 512 numbers of length 1 once opened, a PNG picture
  3  stops bridge.py and fastpipe, starts them again, and counts again: nobody is named by hand this time
  4  kills fastpipe alone: the bridge starts it again and gives it the face from its own copy
  5  forgets the face: the name stops, the row is gone

It prints what it saw and ends with code 0 when every step did what it should. The picture that was stored is
written to --picture (default faces_run.png in the current folder), to look at.
"""
import json
import os
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rtsp_session import WS  # noqa: E402

import psycopg  # noqa: E402


def arg(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


class Client:
    """A viewer of the standing session that keeps every message with the time it came."""

    def __init__(self, port):
        self.ws = WS("127.0.0.1", port)
        self.cv = threading.Condition()
        self.msgs = []          # (monotonic time, message)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                m = self.ws.recv()
                if m is None:
                    break
                if isinstance(m, str):
                    with self.cv:
                        self.msgs.append((time.monotonic(), json.loads(m)))
                        self.cv.notify_all()
        except (OSError, ValueError):
            pass

    def wait(self, what, timeout, start=0):
        """(time, message) of the first message from index `start` on that `what` accepts, or None."""
        t_end = time.monotonic() + timeout
        with self.cv:
            at = start
            while True:
                while at < len(self.msgs):
                    if what(self.msgs[at][1]):
                        return self.msgs[at]
                    at += 1
                left = t_end - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def mark(self):
        with self.cv:
            return len(self.msgs)

    def results(self, start=0):
        with self.cv:
            return [(t, m) for t, m in self.msgs[start:] if "event" not in m and m.get("cam") == 0]


def has_label(label):
    return lambda m: "event" not in m and m.get("cam") == 0 and any(b[6] == label for b in m["b"])


def share(client, label, secs):
    """Of the camera's results in the next `secs` seconds: how many, and the part that carries `label`."""
    at = client.mark()
    time.sleep(secs)
    rs = client.results(at)
    named = sum(1 for _, m in rs if any(b[6] == label for b in m["b"]))
    return len(rs), (named / len(rs) if rs else 0.0)


class Service:
    def __init__(self, env, port, log):
        self.port = port
        self.out = open(log, "ab")
        self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "..", "..", "..", "fastpipe", "service", "bridge.py")], env=env,
                                     stdin=subprocess.DEVNULL, stdout=self.out, stderr=subprocess.STDOUT)
        t_end = time.monotonic() + 30
        while time.monotonic() < t_end:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2).close()
                return
            except OSError:
                time.sleep(0.3)
        raise SystemExit("bridge.py did not come up")

    def readyz(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/readyz", timeout=10) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return json.load(e)

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.out.close()


def main(argv):
    db, cam = arg(argv, "--db"), arg(argv, "--cam")
    if not db or not cam:
        raise SystemExit(__doc__)
    key, name, label = arg(argv, "--key", "a key for this run"), arg(argv, "--name", "E1001"), int(arg(argv, "--label", "0"))
    port, window = int(arg(argv, "--port", "8791")), float(arg(argv, "--window", "12"))
    picture = arg(argv, "--picture", "faces_run.png")
    rec = os.environ.get("FP_REC", "rec_edgeface_s_fp16.plan")
    model = rec[:-5] if rec.endswith(".plan") else rec
    work = tempfile.mkdtemp(prefix="facesrun")
    with open(os.path.join(work, "cameras.json"), "w") as f:
        json.dump([{"url": cam, "id": "gate"}], f)
    env = dict(os.environ, FP_PORT=str(port), FP_HOST="127.0.0.1", FP_CAMERAS=os.path.join(work, "cameras.json"),
               FP_DB=db, FP_FACE_KEY=key, FP_PIPES=os.path.join(work, "pipes"))
    log = os.path.join(work, "bridge.log")
    conn = psycopg.connect(db, autocommit=True)
    crypt = conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
                         "WHERE e.extname = 'pgcrypto'").fetchone()[0]
    conn.execute("DELETE FROM face_templates WHERE model = %s AND label = %s", (model, label))
    ok = True

    def check(what, good, detail=""):
        nonlocal ok
        ok = ok and bool(good)
        print(f"  {'ok  ' if good else 'FAIL'} {what}{': ' + str(detail) if detail != '' else ''}", flush=True)

    # ---- 1: name a face
    print(f"1  first run: name a face {name!r} (label {label}, recogniser {model})", flush=True)
    s = Service(env, port, log)
    c = Client(port)
    first = c.wait(lambda m: "event" not in m and m.get("cam") == 0 and m["b"], 90)
    check("the camera gives results with faces", first)
    if not first:
        s.stop()
        print(open(log, errors="replace").read()[-3000:])
        return 1
    check("nobody carries the label before", not c.wait(has_label(label), 3))
    done = None
    for attempt in range(1, 4):
        at = c.mark()
        time.sleep(6)
        seen = {}
        for _, m in c.results(at):
            for b in m["b"]:
                if b[5]:
                    seen[b[4]] = seen.get(b[4], 0) + 1
        latest = c.results(at)[-1][1]["b"] if c.results(at) else []
        here = [b[4] for b in latest if b[4] in seen]
        if not here:
            continue
        track = max(here, key=lambda t: seen[t])
        at = c.mark()
        c.ws.send({"op": "enroll", "cam": 0, "track": track, "label": label, "name": name})
        got = c.wait(lambda m: m.get("event") in ("enrolled", "enroll_failed") and m.get("label") == label, 12, at)
        if got and got[1]["event"] == "enrolled":
            done = (attempt, track, got[1])
            break
    check("fastpipe stored the face", done, done and f"track {done[1]}, try {done[0]}")
    if not done:
        s.stop()
        return 1
    check("the event the client gets holds no face", sorted(done[2]) == ["cam", "event", "label", "track"], sorted(done[2]))
    check("the name is announced", c.wait(lambda m: m.get("event") == "name" and m.get("label") == label
                                          and m.get("name") == name, 5))
    n1, p1 = share(c, label, window)
    check(f"results that carry the name in the next {window:g} s", p1 > 0, f"{p1:.0%} of {n1}")

    # ---- 2: the row
    print("2  the row in the database", flush=True)
    row = None
    for _ in range(50):
        row = conn.execute("SELECT t.template, t.image, t.image_w, t.image_h, p.employee_id FROM face_templates t "
                           "JOIN people p ON p.id = t.person_id WHERE t.model = %s AND t.label = %s",
                           (model, label)).fetchone()
        if row:
            break
        time.sleep(0.1)
    check("one row for this label and recogniser", row, row and f"person {row[4]!r}, picture {row[2]}x{row[3]}")
    if row:
        emb = bytes(conn.execute(f"SELECT {crypt}.pgp_sym_decrypt_bytea(template, %s) FROM face_templates WHERE "
                                 "model = %s AND label = %s", (key, model, label)).fetchone()[0])
        png = bytes(conn.execute(f"SELECT {crypt}.pgp_sym_decrypt_bytea(image, %s) FROM face_templates WHERE "
                                 "model = %s AND label = %s", (key, model, label)).fetchone()[0])
        v = struct.unpack("<512e", emb) if len(emb) == 1024 else ()
        norm = sum(x * x for x in v) ** 0.5
        check("the table does not hold the embedding itself", emb[:32] not in bytes(row[0]),
              f"{len(bytes(row[0]))} bytes stored for {len(emb)}")
        check("opened with the key: 512 numbers of length 1", len(v) == 512 and abs(norm - 1) < 0.02, f"length {norm:.4f}")
        check("opened with the key: a PNG picture", png[:8] == b"\x89PNG\r\n\x1a\n", f"{len(png)} bytes -> {picture}")
        with open(picture, "wb") as f:
            f.write(png)
    stored = s.readyz().get("faces")
    check("GET /readyz reports the store", stored and stored["state"] == "ready" and stored["stored"] >= 1, stored)

    # ---- 3: everything stops and starts
    print("3  bridge.py and fastpipe stopped and started again: nobody is named by hand", flush=True)
    s.stop()
    # SIGTERM ends bridge.py at once; fastpipe then finds its input closed and exits by itself
    t0 = time.monotonic()
    while time.monotonic() - t0 < 15:
        left = subprocess.run(["pgrep", "-c", "-x", "fastpipe"], capture_output=True, text=True).stdout.strip()
        if left in ("0", ""):
            break
        time.sleep(0.2)
    check("fastpipe is gone before the second start", left in ("0", ""),
          f"{time.monotonic() - t0:.1f} s after bridge.py" if left in ("0", "") else f"{left} still running")
    s = Service(env, port, log)
    c = Client(port)
    said = c.wait(lambda m: m.get("event") == "name" and m.get("label") == label, 90)
    check("the name comes back from the database", said and said[1]["name"] == name, said and said[1])
    face_ok = c.wait(lambda m: m.get("event") == "face" and m.get("label") == label, 5)
    check("fastpipe took the row", face_ok and face_ok[1].get("ok") is True, face_ok and face_ok[1])
    t_first = c.wait(lambda m: "event" not in m and m.get("cam") == 0, 90)
    t_named = c.wait(has_label(label), 60)
    check("the person is named again", t_named,
          t_named and t_first and f"{t_named[0] - t_first[0]:.1f} s after the camera's first result")
    n2, p2 = share(c, label, window)
    check(f"results that carry the name in the next {window:g} s", p2 > 0, f"{p2:.0%} of {n2} (first run: {p1:.0%})")

    # ---- 4: fastpipe alone dies
    print("4  fastpipe killed: the bridge starts it again and gives it the face", flush=True)
    at = c.mark()
    subprocess.run(["pkill", "-9", "-x", "fastpipe"])
    again = c.wait(lambda m: m.get("event") == "name" and m.get("label") == label, 120, at)
    check("the name is given again", again and again[1]["name"] == name)
    t_named = c.wait(has_label(label), 90, c.mark() if not again else at)
    check("the person is named again", t_named)
    n3, p3 = share(c, label, window)
    check(f"results that carry the name in the next {window:g} s", p3 > 0, f"{p3:.0%} of {n3}")

    # ---- 5: forget
    print("5  forget the face", flush=True)
    at = c.mark()
    c.ws.send({"op": "forget", "label": label})
    gone = c.wait(lambda m: m.get("event") == "name" and m.get("label") == label and m.get("name") is None, 5, at)
    check("the name is withdrawn", gone)
    time.sleep(8)       # every track that carried it has been checked again by now
    n4, p4 = share(c, label, window / 2)
    check("no result carries the label any more", p4 == 0, f"{p4:.0%} of {n4}")
    rows = conn.execute("SELECT count(*) FROM face_templates WHERE model = %s AND label = %s", (model, label)).fetchone()[0]
    check("the row is gone", rows == 0, rows)
    s.stop()
    text = open(log, errors="replace").read()
    check("the bridge's log holds neither the key nor an embedding", key not in text and "emb" not in text.replace("embedding", ""))
    print("\n".join("     " + ln for ln in text.splitlines() if "[faces]" in ln or "faces are kept" in ln))
    print("RESULT:", "every step passed" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
