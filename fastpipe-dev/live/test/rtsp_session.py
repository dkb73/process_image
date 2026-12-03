#!/usr/bin/env python3
"""Run one session of IP cameras through the service (bridge.py) and report what it answered (standard library only).

usage: rtsp_session.py [--bridge http://127.0.0.1:8765] [--secs 20] [--zones] [--enroll NAME] [--add-at S] [--video]
                       SRC [SRC ...]
       rtsp_session.py --watch [--bridge ...] [--secs 20] [--zones] [--enroll NAME] [--video]

One SRC per camera: rtsp://...  or  <id>=rtsp://...  (the id is what GET /presence reports as CamID).

  --zones        gives every camera a left zone (1) and a right zone (2)
  --enroll NAME  after 6 s, names a face of camera 0 NAME (the largest one that has been in view for 2 s and has been
                 through recognition; up to 3 tries), then looks for NAME in GET /presence
  --add-at S     starts with the last camera's slot empty and attaches it S seconds later ("camera" command)
  --video        asks for every camera's video ("video" command) and checks the pieces that arrive: how often, how many
                 frames, and whether each frame's number is the number of a result line
  --watch        does not start a session: attaches to the one the service runs from its own camera list (FP_CAMERAS),
                 and does not stop it at the end

Prints the camera events, the result rate per camera, what GET /readyz says about the session, and a summary of
GET /presence for the run.
"""
import base64
import json
import os
import socket
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request


class WS:
    """Just enough of a WebSocket client: masked text frames out; text frames in as str, binary frames as bytes."""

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
        self.s.settimeout(None)
        self.lock = threading.Lock()

    def send(self, obj):
        data = json.dumps(obj).encode()
        n, mask = len(data), os.urandom(4)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        with self.lock:
            self.s.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    def recv(self):
        while True:
            h = self.f.read(2)
            if len(h) < 2:
                return None
            op, n = h[0] & 0x0F, h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self.f.read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self.f.read(8))[0]
            data = self.f.read(n)
            if op == 8:
                return None
            if op == 1:
                return data.decode()
            if op == 2:
                return data


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def main(argv):
    bridge, secs, zones, enroll, add_at, srcs = "http://127.0.0.1:8765", 20.0, False, None, None, []
    video = watch = False
    it = iter(argv)
    for a in it:
        if a == "--bridge":
            bridge = next(it).rstrip("/")
        elif a == "--secs":
            secs = float(next(it))
        elif a == "--zones":
            zones = True
        elif a == "--enroll":
            enroll = next(it)
        elif a == "--add-at":
            add_at = float(next(it))
        elif a == "--video":
            video = True
        elif a == "--watch":
            watch = True
        else:
            cid, sep, url = a.partition("=rtsp")
            srcs.append({"url": "rtsp" + url, "id": cid} if sep else {"url": a, "id": None})
    if not srcs and not watch:
        raise SystemExit(__doc__)
    u = urllib.parse.urlsplit(bridge)
    ws = WS(u.hostname, u.port or 80)
    n = len(srcs) if srcs else 64
    count = [0] * n
    latest = [None] * n
    events, other = [], []
    numbers = [set() for _ in range(n)]          # numbers of the result lines (kept only with --video)
    vid = [{"pieces": 0, "key": 0, "frames": 0, "numbered": 0, "bytes": 0, "times": [], "seqs": [], "bad": 0,
            "codec": 0, "size": ""} for _ in range(n)]
    session = {}
    attached = threading.Event()
    seen = {}                       # camera 0: track -> when it was first seen
    tries = {"n": 0, "pending": False, "done": None}
    ready = threading.Event()
    t0 = [time.time()]

    def reader():
        while True:
            line = ws.recv()
            if line is None:
                return
            if isinstance(line, bytes):                    # about a second of one camera's video (docs/api.md has the layout)
                if len(line) < 24 or line[:4] != b"FPV1":
                    other.append((round(time.time() - t0[0], 1), {"binary message that is not video": len(line)}))
                    continue
                cam, codec, k, w, h = struct.unpack_from("<BBHHH", line, 4)
                v = vid[cam]
                v["pieces"] += 1
                v["codec"], v["size"] = codec, f"{w}x{h}"
                v["times"].append(time.time())
                v["bytes"] += len(line)
                off, first_key = 24 + 16 * k, False
                for j in range(k):
                    seq, size, key = struct.unpack_from("<QIB", line, 24 + 16 * j)
                    au = line[off:off + size]
                    off += size
                    if len(au) != size or au[:3] not in (b"\0\0\1", b"\0\0\0"):
                        v["bad"] += 1
                    v["frames"] += 1
                    first_key = first_key or (j == 0 and key == 1)
                    if seq != 0xFFFFFFFFFFFFFFFF:
                        v["numbered"] += 1
                        v["seqs"].append(seq)
                v["key"] += first_key
                if off != len(line):
                    v["bad"] += 1
                continue
            m = json.loads(line)
            if "event" not in m:
                count[m["cam"]] += 1
                latest[m["cam"]] = m
                if video:
                    numbers[m["cam"]].add(m["seq"])
                if m["cam"] == 0:
                    for b in m["b"]:
                        seen.setdefault(b[4], time.time())
            elif m["event"] == "ready":
                t0[0] = time.time()
                ready.set()
            elif m["event"] == "session":
                session.update(m)
                attached.set()
            elif m["event"] == "camera":
                events.append((round(time.time() - t0[0], 1), m.get("cam"), m.get("state"),
                               f'{m["w"]}x{m["h"]} {m["fps"]:g} fps {m["codec"]}' if m.get("state") == "online" else m.get("detail", "")))
            elif m["event"] in ("enrolled", "enroll_failed"):
                tries["pending"] = False
                if m["event"] == "enrolled":
                    tries["done"] = (round(time.time() - t0[0], 1), m["track"])
            elif m["event"] != "log":
                other.append((round(time.time() - t0[0], 1), m))

    threading.Thread(target=reader, daemon=True).start()
    first = list(srcs)
    if add_at is not None:
        first[-1] = None
    t_start = time.time()
    if watch:
        if not attached.wait(10) or not session.get("standing"):
            raise SystemExit(f"the service is not running cameras of its own (no session event): {other}")
        n = session["cams"]
        srcs = [{"id": c.get("id"), "url": None} for c in sorted(session.get("cameras", []), key=lambda c: c["cam"])]
        srcs += [{"id": None, "url": None}] * (n - len(srcs))
        print("attached to the service's own session: ready %s, %d cameras, zones on %d of them, %d names"
              % (session.get("ready"), n, len(session.get("zones") or {}), len(session.get("names") or {})))
        t0[0] = time.time()
    else:
        ws.send({"op": "start", "sources": first, "zoom": 1.0})
        if not ready.wait(90):
            raise SystemExit(f"the pipeline did not report ready in 90 s: {other}")
    if video:
        for i in range(n):
            ws.send({"op": "video", "cam": i, "on": True})
    if zones:
        for i in range(n):
            ws.send({"op": "zones", "cam": i, "zones": [{"id": 1, "pts": [[0, 0], [0.5, 0], [0.5, 1], [0, 1]]},
                                                        {"id": 2, "pts": [[0.5, 0], [1, 0], [1, 1], [0.5, 1]]}]})
    added = False
    ready_body = None
    while time.time() - t0[0] < secs:
        time.sleep(0.25)
        el = time.time() - t0[0]
        if add_at is not None and not added and el >= add_at:
            added = True
            ws.send({"op": "camera", "cam": n - 1, "url": srcs[-1]["url"], "id": srcs[-1]["id"]})
        if enroll and not tries["done"] and not tries["pending"] and tries["n"] < 3 and el >= 6 and latest[0]:
            now = time.time()
            good = [q for q in latest[0]["b"] if q[5] == 1 and now - seen.get(q[4], now) >= 2]
            if good:
                b = max(good, key=lambda q: (q[2] - q[0]) * (q[3] - q[1]))
                tries["n"] += 1
                tries["pending"] = True
                ws.send({"op": "enroll", "cam": 0, "track": b[4], "label": 0, "name": enroll})
        if ready_body is None and el >= secs - 1.5:
            ready_body = get(bridge + "/readyz")
    el = time.time() - t0[0]
    final = list(count)                                # the reader thread keeps counting during the wait below
    time.sleep(2.5)                                    # let the last seconds finish (presence waits 2 s)
    code, recs = get(bridge + f"/presence?since={int(t_start)}")
    newest = get(bridge + "/presence")[1]
    if not watch:
        ws.send({"op": "stop"})
    time.sleep(0.5)

    print(f"{n} camera(s), {el:.0f} s")
    for i in range(n):
        print(f"  cam {i} ({srcs[i]['id'] or i}): {final[i]} result lines, {final[i] / el:.1f} per second")
    if video:
        for i in range(n):
            v = vid[i]
            gaps = [b - a for a, b in zip(v["times"], v["times"][1:])]
            hit = sum(1 for q in v["seqs"] if q in numbers[i])
            print(f"  cam {i} video: {v['pieces']} pieces ({v['key']} start with a key frame), {v['frames']} frames, "
                  f"{v['numbered']} numbered, {hit} with the number of a result line received here, {v['bad']} malformed; "
                  + (f"{sum(gaps) / len(gaps):.2f} s apart (longest {max(gaps):.2f}), " if gaps else "")
                  + f"{v['bytes'] / max(el, 1) / 1e6 * 8:.2f} Mbit/s, {'H.265' if v['codec'] == 2 else 'H.264'} {v['size']}")
    for e in events:
        print("  event at %5.1f s: cam %s %s %s" % e)
    for t, m in other:
        print(f"  at {t:5.1f} s: {json.dumps(m)[:160]}")
    if ready_body:
        s = ready_body[1]["checks"]["session"]
        print(f"  /readyz {ready_body[0]}: session {s['state']}, {s.get('detail', '')}; cameras "
              + json.dumps([{k: c.get(k) for k in ("id", "state", "w", "h", "fps")} for c in s.get("cameras", [])]))
    print(f"  /presence {code}: {len(recs)} records since the start, {len(newest)} in the newest second")
    groups = {}
    for r in recs:
        g = groups.setdefault((r["CamID"], r["ZoneID"]), {"secs": 0, "unknown": 0, "users": {}})
        g["secs"] += 1
        g["unknown"] += r["Unknown"]
        for name in r["Users"]:
            g["users"][name] = g["users"].get(name, 0) + 1
    for (cam, zone), g in sorted(groups.items()):
        print(f"    CamID {cam} ZoneID {zone}: {g['secs']} seconds, {g['unknown'] / g['secs']:.1f} unknown faces a second, "
              f"users {g['users'] or 'none'}")
    for r in newest[:4]:
        print("    newest:", json.dumps(r))
    if enroll:
        hit = [r for r in recs if enroll in r["Users"]]
        if tries["done"]:
            print(f"  named track {tries['done'][1]} {enroll!r} at {tries['done'][0]} s (try {tries['n']}): "
                  f"{enroll!r} is in {len(hit)} presence records, {len(set(r['Time_stamp'] for r in hit))} different seconds")
            for r in hit[:2]:
                print("    e.g.", json.dumps(r))
        else:
            print(f"  could not name a face on camera 0 in {tries['n']} tries")


if __name__ == "__main__":
    main(sys.argv[1:])
