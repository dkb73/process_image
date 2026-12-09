"""FP_SELFCHECK=1: load the engines once when the bridge starts, and remember how that went."""
import os
import subprocess
import threading
import time

from bridge_parts.core.config import FASTPIPE, PIPES, SELFCHECK, SELFCHECK_TIMEOUT_S
from bridge_parts.core.log import log
from bridge_parts.sessions.process import fastpipe_args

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
