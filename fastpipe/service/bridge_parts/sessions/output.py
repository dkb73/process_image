"""What fastpipe prints, line by line: results go to the presence records and the clients, events are acted on."""
import json
import os
import threading
import time

from bridge_parts.core.config import CLIPS, UPLOADS, VIDEO, VIDEO_MODE
from bridge_parts.core.log import log, no_address
from bridge_parts.core.state import clients, hub, presence
from bridge_parts.sessions.enroll import name_line


class OutputPart:
    """The part of Session that reads fastpipe's output and passes it on."""

    def send(self, text, *, frame_result=False):
        """One text message to whoever watches this session: the client that owns it, or every client."""
        with hub:
            for c in (self.owner,) if self.owner else clients:
                if not frame_result or c.wants_results:
                    c.send(text)

    def _stdout(self):
        try:
            for raw in self.proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._line(line)
        except Exception as e:      # a reader that stops leaves fastpipe stuck on its output: end the run instead
            log("reading fastpipe's output failed:", type(e).__name__, no_address(str(e)))
            self.proc.kill()
        code = self.proc.wait()
        log("fastpipe exited", code)
        with hub:
            was_alive, self.alive = self.alive, False
            self._photo_end("refused", "the pipeline stopped")
        self.ctl.put(None)
        if was_alive and self.owner:        # the standing session's viewers are told by run_standing
            self.send(json.dumps({"event": "stopped", "code": code}))
        self.done.set()

    def _line(self, line):
        """One line of fastpipe's output."""
        if self.gone:
            return
        if self.photo_tag and line.startswith(self.photo_tag):
            return self._photo_result(line)     # the photo slot: its results go to nobody
        if line.startswith('{"cam"'):       # a result line: the pipeline is answering
            now = time.monotonic()
            if self.t_first is None:
                self.t_first = now
            self.t_out = now
            self.results_out += 1
            self.t_wait = None
            if self.record:
                presence.feed(line, time.time())
            return self.send(line, frame_result=True)
        if line.startswith('{"event":"video"'):
            return self._video_piece(line)      # never passed on: the line holds a path on this machine
        if line.startswith('{"event":"video_failed"'):
            return self._video_failed(line)     # not passed on: the subscribers get a video event of ours
        if "rtsp" in line:
            line = no_address(line)
        line = self.scrub(line)
        note = name = photo = None
        # In one step with the send: a client that connects just now learns of this line from its session event or
        # from the line itself, never from neither.
        with hub:
            if not self.ready and line.startswith('{"event":"ready"'):
                # fastpipe has opened its ends of the pipes: connect ours, then tell the browser to start sending
                for i in range(self.slots):
                    threading.Thread(target=self._writer, args=(i,), daemon=True).start()
                self.ready = True
                try:        # every client learns whether the video is drawn by fastpipe or the camera's own, and
                    # how many cameras the session has (fastpipe counts the photo slot too)
                    line = json.dumps(dict(json.loads(line), cams=self.cams, video=VIDEO), separators=(",", ":"))
                except ValueError:
                    pass
                self._apply()
            elif line.startswith('{"event":"camera"'):
                if self._photo_camera(line):
                    line = None
                else:
                    note = self._camera_event(line)
            elif line.startswith('{"event":"enroll'):
                name, line = self._enrolled(line)
                if line and self._photo_answer(line):
                    line, photo = None, True
            if line:
                self.send(line)
            if name and (photo or not self.owner):  # every viewer shows the same name; and the name of a face
                self.send(name)                     # from a photo is news to the client that owns the session
        if note:
            log(note)

    def _apply(self):
        """fastpipe is ready: give it what this session has by now. The network cameras, then the zones, then the
        video relays that have a subscriber. The caller holds hub."""
        for i, u in enumerate(self.urls):
            if u:
                self.control(f"C {i} {u}")
        for cam, zones in sorted(self.zones.items()):
            if zones:
                self.zone_controls(cam, zones)
        for cam, subs in sorted(self.video.items()):
            if subs:
                self.control(f"V {cam} {VIDEO_MODE}")
        for label, name in sorted(self.names.items()):
            self.control(name_line(label, name))
        self.load_faces()
        if self.photo:              # a photo that came before fastpipe was ready
            self._photo_play()

    def _stderr(self):
        for raw in self.proc.stderr:
            line = self.scrub(no_address(raw.decode("utf-8", "replace").rstrip()))
            if line:
                log("[fastpipe]", line)
                if not self.gone:
                    self.send(json.dumps({"event": "log", "line": line[:300]}))

    def scrub(self, text):
        """`text` with the server paths of this session's files (and their folders) blanked: fastpipe may name one."""
        for p in sorted({u for u in self.urls if u and "://" not in u}, key=len, reverse=True):
            text = text.replace(p, "(file)")
        if "/" in text:
            for d in (UPLOADS, os.path.realpath(UPLOADS), CLIPS, os.path.realpath(CLIPS)):
                text = text.replace(d, "(folder)")
        return text

    def _camera_event(self, line):
        """fastpipe says a network camera is connecting, online or offline. Returns a line for the log."""
        try:
            m = json.loads(line)
            i = int(m["cam"])
        except (ValueError, KeyError, TypeError):
            return None
        if not 0 <= i < self.cams:
            return None
        self.net[i] = {k: m.get(k) for k in ("state", "w", "h", "fps", "codec", "detail")}
        self._net_clock()
        return f"camera {i} {m.get('state')} {m.get('detail') or ''}".rstrip()

    def _net_clock(self):
        online = any(c and c["state"] == "online" for c in self.net)
        if not online:
            self.t_net = None
        elif self.t_net is None:
            self.t_net = time.monotonic()
