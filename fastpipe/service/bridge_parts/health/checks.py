"""The files a session needs: the fastpipe binary, its shared libraries, the engines and the thresholds."""
import os
import subprocess
import threading
import time

from bridge_parts.core.config import FASTPIPE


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
