#!/usr/bin/env python3
"""(WSL) run fastpipe --live directly (no bridge) on a mix of pushed and network cameras, and report what came back.

usage: live_run.py [--bin B] [--engines E] [--secs T] [--zones] [--brief] [--out results.json] SRC [SRC ...]
       live_run.py --compare a.json b.json [CAM_A CAM_B]

One SRC per camera slot:
  file.h264            a raw H.264 file pushed through the camera's pipe at 30 frames per second, in a loop
  rtsp://...           a network camera, attached as soon as the pipeline is ready
  @5:rtsp://...        the same, attached 5 s after the pipeline is ready
  none                 an empty slot
Add ~12 to a network camera to detach it 12 s after the pipeline is ready (rtsp://...~12).

--zones   splits every camera into a left zone (1) and a right zone (2) and checks the zone of every box
--brief   prints one line for all cameras instead of one line per camera
--out     writes every result as {camera: {frame number: [[x1,y1,x2,y2,track,zone], ...]}} for --compare
--compare prints how well the boxes of two runs agree, frame by frame (same clip, same frame numbers)
"""
import json
import os
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rtsp_server import access_units, nal_units  # noqa: E402


def iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h)


def compare(pa, pb, ca="0", cb="0"):
    a, b = json.load(open(pa))[ca], json.load(open(pb))[cb]
    seqs = sorted(set(a) & set(b), key=int)
    same_n = boxes = hit = 0
    tot = 0.0
    for s in seqs:
        x, y = a[s], list(b[s])
        same_n += len(x) == len(y)
        for p in x:
            boxes += 1
            best = max(y, key=lambda q: iou(p, q), default=None)
            if best is not None and iou(p, best) > 0:
                v = iou(p, best)
                tot += v
                hit += v >= 0.9
                y.remove(best)
    print(f"{os.path.basename(pa)}[{ca}] against {os.path.basename(pb)}[{cb}]: {len(seqs)} frames in both "
          f"(of {len(a)} and {len(b)}), same box count on {same_n}, {boxes} boxes, "
          f"{100.0 * hit / max(1, boxes):.1f}% overlap 0.9 or more, mean overlap {tot / max(1, boxes):.3f}")


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))] if v else 0.0


def main(argv):
    if argv and argv[0] == "--compare":
        return compare(argv[1], argv[2], *(argv[3:5] if len(argv) >= 5 else ("0", "0")))
    binp, engines, secs, zones, out, srcs = "/root/fastpipe/build/fastpipe", "/root/fastpipe/engines", 10.0, False, None, []
    brief = False
    it = iter(argv)
    for a in it:
        if a == "--bin":
            binp = next(it)
        elif a == "--engines":
            engines = next(it)
        elif a == "--secs":
            secs = float(next(it))
        elif a == "--zones":
            zones = True
        elif a == "--brief":
            brief = True
        elif a == "--out":
            out = next(it)
        else:
            srcs.append(a)
    if not srcs:
        raise SystemExit(__doc__)
    n = len(srcs)
    pipes = f"/tmp/fprun{os.getpid()}"
    os.makedirs(pipes, exist_ok=True)
    for i in range(n):
        p = f"{pipes}/cam{i}.h264"
        if os.path.exists(p):
            os.unlink(p)
        os.mkfifo(p)
    rec = os.environ.get("FP_REC", "rec_edgeface_s_fp16.plan")
    args = [binp, "--det", f"{engines}/det_r384_fp16.plan", "--rec", f"{engines}/{rec}",
            "--live", f"{pipes}/cam{{r}}.h264", "--live-size", "1280x720", "--live-fps", "30", "--counts", str(n),
            "--analyze-fps", "10", "--min-batch", "1", "--max-wait-ms", "0", "--recheck-s", "1", "--det-zoom", "1",
            "--out", f"{pipes}/out", "--tag", "live"]
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=os.path.dirname(os.path.dirname(binp)))
    res = [dict() for _ in range(n)]          # per camera: frame number -> boxes
    ms = [[] for _ in range(n)]
    t_res = [[] for _ in range(n)]            # arrival time of every result line
    events, errs = [], []
    ready = threading.Event()
    t_ready = [0.0]
    size = [(1280, 720)] * n

    def rd_err():
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if "[live]" in line or "rror" in line:
                errs.append(line)

    def rd_out():
        for raw in proc.stdout:
            line = raw.decode().strip()
            if line.startswith('{"cam"'):
                m = json.loads(line)
                res[m["cam"]][m["seq"]] = [b[:5] + [b[7]] for b in m["b"]]
                t_res[m["cam"]].append(time.time())
                if m["det"]:
                    ms[m["cam"]].append(m["ms"])
            elif line.startswith('{"event":"ready"'):
                t_ready[0] = time.time()
                ready.set()
            elif line.startswith('{"event"'):
                m = json.loads(line)
                if m["event"] == "camera":
                    events.append((round(time.time() - t_ready[0], 1), m["cam"], m["state"],
                                   f'{m["w"]}x{m["h"]} {m["fps"]:g} fps {m["codec"]}' if m["state"] == "online" else m["detail"]))
                    if m["state"] == "online":
                        size[m["cam"]] = (m["w"], m["h"])

    threading.Thread(target=rd_err, daemon=True).start()
    threading.Thread(target=rd_out, daemon=True).start()
    if not ready.wait(90):
        proc.kill()
        raise SystemExit("fastpipe did not report ready in 90 s:\n" + "\n".join(errs[-10:]))
    lock = threading.Lock()

    def control(line):
        with lock:
            proc.stdin.write((line + "\n").encode())
            proc.stdin.flush()

    stop = threading.Event()

    def push(i, path):
        units = access_units(nal_units(open(path, "rb").read()))
        aus = [b"".join(b"\x00\x00\x00\x01" + u for u in f) for f in units]
        with open(f"{pipes}/cam{i}.h264", "wb", buffering=0) as w:
            t0, s = time.time(), 0
            while not stop.is_set():
                d = aus[s % len(aus)]
                try:
                    w.write(b"FPAU" + struct.pack("<IQ", len(d), s) + d)
                except OSError:
                    return
                s += 1
                dt = t0 + s / 30 - time.time()
                if dt > 0:
                    time.sleep(dt)

    def later(delay, line):
        if not stop.wait(delay):
            control(line)

    for i, s in enumerate(srcs):
        if zones:
            control(f"Z {i} 2 1 4 0 0 0.5 0 0.5 1 0 1 2 4 0.5 0 1 0 1 1 0.5 1")
        if s == "none":
            continue
        if "rtsp://" in s or "rtsps://" in s:
            delay, off = 0.0, None
            if s.startswith("@"):
                d, s = s[1:].split(":", 1)
                delay = float(d)
            if "~" in s:
                s, o = s.rsplit("~", 1)
                off = float(o)
            threading.Thread(target=later, args=(delay, f"C {i} {s}"), daemon=True).start()
            if off is not None:
                threading.Thread(target=later, args=(off, f"C {i} -"), daemon=True).start()
        else:
            threading.Thread(target=push, args=(i, s), daemon=True).start()
    time.sleep(secs)
    stop.set()
    t_q = time.time()
    control("Q")
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    print(f"{n} camera(s), {secs:g} s, exit {proc.returncode} {time.time() - t_q:.1f} s after the quit command")
    if brief:
        fr = [len(r) for r in res]
        gaps = [max((b - a for a, b in zip(t, t[1:])), default=0.0) for t in t_res]
        print(f"  frames per camera {min(fr)} to {max(fr)}, cameras with none {sum(1 for f in fr if not f)}, "
              f"pipeline ms p50 {pct([pct(m, 0.5) for m in ms], 0.5):.0f}, worst camera p95 {max(pct(m, 0.95) for m in ms):.0f}, "
              f"longest gap on any camera {max(gaps):.2f} s, online events {sum(1 for e in events if e[2] == 'online')}, "
              f"offline events {sum(1 for e in events if e[2] == 'offline')}")
    for i in range(n if not brief else 0):
        seqs = sorted(res[i])
        nb = [len(res[i][q]) for q in seqs]
        gaps = [b - a for a, b in zip(t_res[i], t_res[i][1:])]
        line = (f"  cam {i} {srcs[i][-40:]:>40}: {len(seqs)} frames"
                + (f" (numbers {seqs[0]}..{seqs[-1]})" if seqs else "")
                + f", {sum(nb) / max(1, len(nb)):.2f} boxes per frame, pipeline ms p50 {pct(ms[i], 0.5):.0f} p95 {pct(ms[i], 0.95):.0f}"
                + (f", longest gap {max(gaps):.2f} s" if gaps else ""))
        if zones and seqs:
            w = size[i][0]
            good = tot = 0
            for q in seqs:
                for b in res[i][q]:
                    cx = int(0.5 * (b[0] + b[2]))
                    if abs(cx - w / 2) < 2:
                        continue            # on the border between the two zones
                    tot += 1
                    good += b[5] == (1 if cx < w / 2 else 2)
            line += f", zone right on {good} of {tot} boxes"
        print(line)
    for e in events if not brief else [e for e in events if e[2] != "online"][:6]:
        print("  event at %5.1f s: cam %d %s %s" % e)
    for e in errs[:8]:
        print("  stderr:", e[:200])
    if out:
        json.dump({str(i): {str(q): v for q, v in res[i].items()} for i in range(n)}, open(out, "w"))
    for i in range(n):
        try:
            os.unlink(f"{pipes}/cam{i}.h264")
        except OSError:
            pass


if __name__ == "__main__":
    main(sys.argv[1:])
