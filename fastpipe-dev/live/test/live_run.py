#!/usr/bin/env python3
"""(WSL) run fastpipe --live directly (no bridge) on a mix of pushed and network cameras, and report what came back.

usage: live_run.py [--bin B] [--engines E] [--secs T] [--zones] [--brief] [--out results.json]
                   [--video | --video-drawn] [--video-out PREFIX] SRC [SRC ...]
       live_run.py --compare a.json b.json [CAM_A CAM_B]

One SRC per camera slot:
  file.h264            a raw H.264 file pushed through the camera's pipe at 30 frames per second, in a loop
  rtsp://...           a network camera, attached as soon as the pipeline is ready
  file:/path/clip.mp4  a video file the pipeline reads itself, at the file's frame rate, in a loop
  @5:rtsp://...        the same, attached 5 s after the pipeline is ready
  none                 an empty slot
Add ~12 to a network camera to detach it 12 s after the pipeline is ready (rtsp://...~12).

--zones   splits every camera into a left zone (1) and a right zone (2) and checks the zone of every box
--brief   prints one line for all cameras instead of one line per camera
--video   turns on the video relay of every network camera and checks the one-second pieces it writes: their
          format, their rhythm, and that every frame in them carries the number of a result
--video-drawn  asks every camera, pushed ones too, for its video with the boxes drawn in the picture (V <cam> 2)
          instead, and checks those pieces the same way; it also prints how late the video is
--video-cams K  only the first K cameras are asked for their video (default: all)
--video-out PREFIX  also writes each camera's pieces back to back to PREFIX.cam<N>.h264 / .h265 and counts the frames
          FFmpeg decodes from it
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
    brief = video = drawn = False
    video_out = None
    video_cams = 1 << 30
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
        elif a == "--video":
            video = True
        elif a == "--video-drawn":
            video = drawn = True
        elif a == "--video-cams":
            video_cams = int(next(it))
        elif a == "--video-out":
            video, video_out = True, next(it)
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
            "--out", f"{pipes}/out", "--tag", "live"] + (["--live-video", pipes] if video else [])
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=os.path.dirname(os.path.dirname(binp)))
    res = [dict() for _ in range(n)]          # per camera: frame number -> boxes
    res_w = [dict() for _ in range(n)]        # per camera: frame number -> frame width at that time
    ms = [[] for _ in range(n)]
    t_res = [[] for _ in range(n)]            # arrival time of every result line
    events, errs = [], []
    vid = [{"pieces": 0, "key_pieces": 0, "frames": 0, "numbered": [], "bytes": 0, "t": [], "bad": [], "codec": 0,
            "size": None, "started": False, "written": 0, "biggest": 0, "late": [], "drawn": 0} for _ in range(n)]
    mode = 2 if drawn else 1

    def piece(m):
        v = vid[m["cam"]]
        d = open(m["file"], "rb").read()
        os.unlink(m["file"])
        cam, codec, cnt, w, h, fps1000 = struct.unpack_from("<BBHHHI", d, 4)
        ent = [struct.unpack_from("<QIB", d, 24 + 16 * i) for i in range(cnt)]
        if d[:4] != b"FPV1" or cam != m["cam"] or cnt != m["n"] or 24 + 16 * cnt + sum(e[1] for e in ent) != len(d) \
                or len(d) != m["bytes"] or bool(ent[0][2]) != bool(m["key"]):
            v["bad"].append(m["file"])
            return
        v["pieces"] += 1
        v["key_pieces"] += ent[0][2]
        v["frames"] += cnt
        v["bytes"] += len(d)
        v["biggest"] = max(v["biggest"], cnt)
        v["t"].append(time.time())
        v["late"].append(time.time() - struct.unpack_from("<d", d, 16)[0])      # since the piece's first frame arrived
        v["drawn"] += codec >> 7
        codec &= 0x7F                       # bit 0x80: the boxes are drawn in the picture
        v["codec"], v["size"] = codec, (w, h, fps1000 / 1000)
        off = 24 + 16 * cnt
        for seq, size, key in ent:
            v["numbered"].append(None if seq == 0xFFFFFFFFFFFFFFFF else seq)
            au = d[off:off + size]
            off += size
            if au[:3] != b"\x00\x00\x01" and au[:4] != b"\x00\x00\x00\x01":
                v["bad"].append("a frame that does not start with a start code")
            if video_out and (v["started"] or key):          # a decoder can only start at a key frame
                v["started"] = True
                v["written"] += 1
                with open(f"{video_out}.cam{cam}.{'h264' if codec == 1 else 'h265'}", "ab") as f:
                    f.write(au)
    ready = threading.Event()
    t_ready = [0.0]
    size = [(1280, 720)] * n

    def rd_err():
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if "[live]" in line or "[video]" in line or "rror" in line:
                errs.append(line)

    def rd_out():
        for raw in proc.stdout:
            line = raw.decode().strip()
            if line.startswith('{"cam"'):
                m = json.loads(line)
                res[m["cam"]][m["seq"]] = [b[:5] + [b[7]] for b in m["b"]]
                res_w[m["cam"]][m["seq"]] = size[m["cam"]][0]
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
                elif m["event"] == "video":
                    piece(m)
                elif m["event"] == "video_failed":      # the pipeline gave up on a camera's drawn video
                    errs.append(line)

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
        if "rtsp://" in s or "rtsps://" in s or s.startswith("file:"):
            delay, off = 0.0, None
            if s.startswith("file:"):
                s = s[5:]               # the pipeline takes a path with no "://" as a video file
            if s.startswith("@"):
                d, s = s[1:].split(":", 1)
                delay = float(d)
            if "~" in s:
                s, o = s.rsplit("~", 1)
                off = float(o)
            threading.Thread(target=later, args=(delay, f"C {i} {s}"), daemon=True).start()
            if video and i < video_cams:
                if video_out:
                    for ext in ("h264", "h265"):
                        if os.path.exists(f"{video_out}.cam{i}.{ext}"):
                            os.unlink(f"{video_out}.cam{i}.{ext}")
                threading.Thread(target=later, args=(delay, f"V {i} {mode}"), daemon=True).start()
            if off is not None:
                threading.Thread(target=later, args=(off, f"C {i} -"), daemon=True).start()
        else:
            threading.Thread(target=push, args=(i, s), daemon=True).start()
            if drawn and i < video_cams:
                threading.Thread(target=later, args=(0.0, f"V {i} 2"), daemon=True).start()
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
            good = tot = 0
            for q in seqs:
                w = res_w[i][q]             # a camera can change its frame size while it is watched
                for b in res[i][q]:
                    cx = int(0.5 * (b[0] + b[2]))
                    if abs(cx - w / 2) < 2:
                        continue            # on the border between the two zones
                    tot += 1
                    good += b[5] == (1 if cx < w / 2 else 2)
            line += f", zone right on {good} of {tot} boxes"
        print(line)
    for i in range(n if video else 0):
        v = vid[i]
        if not v["pieces"]:
            if ("rtsp" in srcs[i] or drawn) and i < video_cams:
                print(f"  cam {i} video: no pieces")
            continue
        num = [q for q in v["numbered"] if q is not None]
        gaps = [b - a for a, b in zip(v["t"], v["t"][1:])]
        line = (f"  cam {i} video: {v['pieces']} pieces ({v['key_pieces']} start with a key frame), {v['frames']} frames, "
                f"{v['frames'] / v['pieces']:.1f} per piece (most {v['biggest']}), {v['bytes'] / v['pieces'] / 1024:.0f} KB per piece, "
                f"{pct(gaps, 0.5):.2f} s apart (longest {max(gaps, default=0):.2f} s), "
                f"{len(num)} frames carry a number, {sum(1 for q in num if q in res[i])} of those have a result, "
                f"{sum(1 for a, b in zip(num, num[1:]) if b <= a)} out of order, header says {v['size'][0]}x{v['size'][1]} "
                f"{v['size'][2]:g} fps codec {v['codec']}, bad pieces {len(v['bad'])}, "
                f"{v['drawn']} pieces say the boxes are drawn, first frame of a piece {pct(v['late'], 0.5) * 1000:.0f} ms old "
                f"when the piece is read (95%: {pct(v['late'], 0.95) * 1000:.0f} ms)")
        if num and t_res[i]:        # how late the video started, and how many frames are missing inside it
            line += (f"; first piece {v['t'][0] - t_res[i][0]:.1f} s after the first result, it starts at frame {num[0]}, "
                     f"{max(num) - min(num) + 1 - len(set(num))} frame numbers missing inside the video")
        if video_out and v["written"]:
            path = f"{video_out}.cam{i}.{'h264' if v['codec'] == 1 else 'h265'}"
            try:
                r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                    "stream=nb_read_frames,width,height", "-of", "csv=p=0", path],
                                   capture_output=True, text=True, timeout=120)
                line += f"; FFmpeg decodes {r.stdout.strip() or r.stderr.strip()[:80]} from the {v['written']} frames written"
            except (OSError, subprocess.TimeoutExpired) as e:
                line += f"; ffprobe: {e}"
        print(line)
        for b in v["bad"][:3]:
            print("    bad:", b)
    left = [f for f in os.listdir(pipes) if f.endswith((".fpv", ".tmp"))]
    if video:
        print(f"  piece files left behind: {len(left)}")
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
