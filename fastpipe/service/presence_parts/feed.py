"""Input: one result line of the pipeline is counted into its second."""
import json
import math

from presence_parts.second import _CamSecond, _vote


class FeedPart:
    """The part of Presence that takes result lines."""

    def feed(self, line, t_recv=None):
        """Count one result line of the pipeline: a str, bytes, or an already parsed dict.

        `t_recv` is time.time() when the line arrived. The default is now, and a time ahead of the clock is taken as
        now. Events and malformed lines are ignored, and so are malformed faces within a line. Returns True when the
        line was counted."""
        now = self._clock()
        if t_recv is None or t_recv > now:
            t_recv = now
        if isinstance(line, dict):
            d = line
        else:
            try:
                d = json.loads(line)
            except (TypeError, ValueError, RecursionError):
                return False
            if not isinstance(d, dict):
                return False
        if "event" in d:
            return False
        cam, ms, faces = d.get("cam"), d.get("ms", 0.0), d.get("b")
        if type(cam) is not int or cam < 0 or type(ms) not in (int, float) or not isinstance(faces, (list, tuple)):
            return False
        try:
            lag = ms / 1000.0
            if not math.isfinite(lag):
                return False
            sec = math.floor(t_recv - lag if lag > 0.0 else t_recv)     # the second the frame was captured in
        except (OverflowError, ValueError):
            return False
        with self._lock:
            if now >= self._due:
                self._roll(now)
            if sec < self._closed:
                self.late += 1
                return False
            cams = self._open.get(sec)
            if cams is None:
                cams = self._open[sec] = {}
            cs = cams.get(cam)
            if cs is None:
                cs = cams[cam] = _CamSecond()
            i = cs.frames = cs.frames + 1
            cs.zones = self._zones.get(cam, ())
            tracks = cs.tracks
            for f in faces:
                try:
                    track, label, zone = f[4], f[6], f[7]
                except (TypeError, IndexError, KeyError):
                    continue
                if type(track) is not int or type(label) is not int or type(zone) is not int:
                    continue
                tr = tracks.get(track)
                if tr is None:
                    tr = tracks[track] = [0, 0, {}, None]
                elif tr[1] == i:
                    continue                    # the same track twice in one frame: count it once
                tr[0] += 1
                tr[1] = i
                _vote(tr[2], zone if zone > 0 else 0, i)
                # The line's `recognised` flag is not used: `label` is -1 whenever the face matched nobody.
                if label >= 0:
                    if tr[3] is None:
                        tr[3] = {}
                    _vote(tr[3], label, i)
        return True
