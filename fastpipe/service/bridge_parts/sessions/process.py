"""A session's fastpipe process: its command line, its camera pipes, and the control lines that go to it."""
import os
import queue
import re
import struct
import subprocess
import threading
import time

from bridge_parts.core.config import DET, ENGINES, FASTPIPE, INPUT_GAP_S, PIPES, REC
from bridge_parts.core.log import log
from bridge_parts.core.state import hub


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
            # where the video pieces of network cameras go (off until a client asks for a camera's video)
            "--live-video", pipes,
            "--out", f"{pipes}/out", "--tag", "live"]


class ProcessPart:
    """The part of Session that starts fastpipe, feeds it frames and control lines, and stops it."""

    def launch(self):
        """Make the camera pipes and start fastpipe. OSError when that cannot be done."""
        os.makedirs(PIPES, exist_ok=True)
        for name in os.listdir(PIPES):          # video pieces that a run which crashed left behind
            if re.fullmatch(r"cam\d+\.d?\d+\.fpv(\.tmp)?", name):
                try:
                    os.unlink(f"{PIPES}/{name}")
                except OSError:
                    pass
        for i in range(self.slots):
            p = f"{PIPES}/cam{i}.h264"
            if os.path.exists(p):
                os.unlink(p)
            os.mkfifo(p)
            self.paths.append(p)
        args = fastpipe_args(PIPES, self.slots, self.zoom)
        log("starting", " ".join(args))
        self.t_start = time.monotonic()
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     cwd=os.path.dirname(os.path.dirname(FASTPIPE)))
        self.alive = True
        threading.Thread(target=self._stdout, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()
        threading.Thread(target=self._control, daemon=True).start()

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
        """Queue one control line for fastpipe. Never waits."""
        if self.alive:
            self.ctl.put((line + "\n").encode())

    def _control(self):
        """Writes the queued control lines to fastpipe. On a thread of its own: a write waits when fastpipe is busy,
        and neither the thread that reads fastpipe's output nor anyone holding hub may wait with it."""
        try:
            while True:
                item = self.ctl.get()
                if item is None:            # stop() or the end of fastpipe
                    break
                if isinstance(item, threading.Event):
                    item.set()              # settle() waits for this
                    continue
                self.proc.stdin.write(item)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass

    def settle(self):
        """Wait, 10 s at most, until the control lines queued so far are written. A client's next command is read
        only after this, so no client can queue lines faster than fastpipe takes them."""
        mark = threading.Event()
        self.ctl.put(mark)
        t0 = time.monotonic()
        while self.alive and not mark.wait(0.2) and time.monotonic() - t0 < 10:
            pass

    def stop(self):
        self.quit = True
        with hub:
            self._photo_end("refused", "the session ended")
        if not self.alive:
            return
        self.control("Q")
        self.alive = False
        self.ctl.put(None)          # fastpipe's input is closed once the Q is written
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        log("session stopped")
