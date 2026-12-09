"""Is a GPU visible? One of the checks of GET /readyz."""
import subprocess
import threading
import time

from bridge_parts.core.config import GPU_CACHE_S, GPU_TIMEOUT_S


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
