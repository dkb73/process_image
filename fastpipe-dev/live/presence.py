#!/usr/bin/env python3
"""Who is in each camera, one record per second (standard library only, Python 3.9 or newer).

Give every result line of the pipeline to Presence.feed(). Presence.records() then returns, for each finished second,
one record per camera, and one per zone when the camera has zones:

    {"CamID": "0", "ZoneID": "3", "Time_stamp": "2026-12-03T10:15:42Z", "Users": ["user_2"], "Unknown": 1}

The rules:
  - A second is a whole UTC second of capture time. Capture time is the arrival time minus the line's `ms`.
  - A second is finished, and only then returned, once the clock is `grace_s` past its end. A line that arrives
    after that is dropped and counted in `late`.
  - A track is present in a second when it is in at least `min_frames` of the camera's frames of that second. When
    the camera delivered fewer frames than that, one appearance is enough.
  - A present track is put in the zone it was in most often and named after the label it had most often; a tie goes
    to the one seen latest. A track with no label in any frame of the second counts as unknown.
  - A camera with zones gets one record per zone for every second it delivered a frame, empty when nobody is there,
    and a "0" record only when somebody is outside every zone. A camera without zones gets one "0" record.
  - A camera that delivered no frame in a second gets no record for it.

Not tested against the running pipeline: the tests in test/test_presence.py use made-up lines.
"""
import json
import math
import threading
import time
from collections import deque
from datetime import datetime, timedelta

_EPOCH = datetime(1970, 1, 1)
_NEVER = float("-inf")


def _stamp(sec):
    """Unix second -> "2026-12-03T10:15:42Z"."""
    return (_EPOCH + timedelta(seconds=sec)).isoformat() + "Z"


def _vote(votes, key, i):
    """Count one frame for `key`. `i` is the frame's number within the second, so it also says which came last."""
    v = votes.get(key)
    if v is None:
        votes[key] = [1, i]
    else:
        v[0] += 1
        v[1] = i


def _top(votes):
    """The key with the most frames; a tie goes to the one seen latest."""
    if len(votes) == 1:
        for key in votes:
            return key
    return max(votes, key=votes.__getitem__)    # compares [frames, last frame]


class _CamSecond:
    """What one camera delivered in one second. No boxes are kept."""
    __slots__ = ("frames", "zones", "tracks")

    def __init__(self):
        self.frames = 0     # result lines counted
        self.zones = ()     # the camera's zone ids when its latest line arrived
        self.tracks = {}    # track id -> [frames it was in, the last of them, {zone: vote}, {label: vote} or None]


class Presence:
    """Turns the pipeline's result lines into per-second presence records. Every method may be called from any thread.

    grace_s     how long after its end a second still takes late lines; it is returned only after that
    min_frames  frames a track must be in to count as present
    history_s   how many finished seconds are kept
    clock       returns the wall-clock time in unix seconds (tests pass their own)
    """

    def __init__(self, grace_s=2.0, min_frames=2, history_s=600, clock=time.time):
        self.grace_s = max(0.0, float(grace_s))
        self.min_frames = max(1, int(min_frames))
        self.history_s = max(1.0, float(history_s))
        self._clock = clock
        self._lock = threading.Lock()
        self._clear()

    def _clear(self):
        self.late = 0               # lines dropped because their second was already finished
        self._cams = {}             # camera slot -> CamID
        self._zones = {}            # camera slot -> sorted tuple of zone ids
        self._names = {}            # gallery row -> name
        self._gone = set()          # gallery rows that hold nobody any more (drop)
        self._open = {}             # second -> {camera slot: _CamSecond}: the seconds not finished yet
        self._hist = deque()        # (second, Time_stamp, rows) of the finished seconds, oldest first
        self._closed = _NEVER       # every second that starts before this one is finished. It never goes back
        self._due = _NEVER          # clock time at which the next second finishes

    # ------------------------------------------------------------------------------------------------------ input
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

    # --------------------------------------------------------------------------------------------------- settings
    def set_camera(self, cam, cam_id):
        """Report camera slot `cam` as CamID `cam_id` (None: back to the slot number). Applies to the seconds that
        finish from now on."""
        cam = int(cam)
        with self._lock:
            self._roll(self._clock())
            if cam_id is None:
                self._cams.pop(cam, None)
            else:
                self._cams[cam] = str(cam_id)

    def set_zones(self, cam, zones):
        """The zones now defined on camera slot `cam`: a list of {"id": int, ...}, as in the `zones` command. It
        replaces the list before it; an empty list clears it. Entries without a usable id are skipped. A second uses
        the list that was set when the camera's last line of that second arrived."""
        cam = int(cam)
        ids = set()
        for z in zones if isinstance(zones, (list, tuple)) else ():
            try:
                zid = int(z["id"])
            except (TypeError, KeyError, ValueError, OverflowError):
                continue
            if zid > 0:
                ids.add(zid)
        with self._lock:
            if ids:
                self._zones[cam] = tuple(sorted(ids))
            else:
                self._zones.pop(cam, None)

    def set_name(self, label, name):
        """Report gallery row `label` as `name` (None: back to "user_<label>"). Applies to the seconds that finish
        from now on."""
        label = int(label)
        with self._lock:
            self._roll(self._clock())
            if name is None:
                self._names.pop(label, None)
            else:
                self._names[label] = str(name)
                self._gone.discard(label)

    def drop(self, label, gone=True):
        """Gallery row `label` holds nobody any more: a track that still carries it counts as a face with no name,
        and the row's name is dropped. gone=False: a face was stored in the row again. Applies to the seconds that
        finish from now on."""
        label = int(label)
        with self._lock:
            self._roll(self._clock())
            if gone:
                self._names.pop(label, None)
                self._gone.add(label)
            else:
                self._gone.discard(label)

    def reset(self):
        """Forget everything: the records, and the camera ids, zones and names that were set."""
        with self._lock:
            self._clear()

    def finish_open(self):
        """Finish every second that is still open, now, under the camera ids and names as they are set. For a change
        of the camera list: afterwards a slot may mean another camera, and no line of the old one may be counted for
        it. The finished records stay. Lines that still arrive for the seconds finished here are dropped as late."""
        with self._lock:
            now = self._clock()
            self._roll(now)
            closed = max(self._closed, math.floor(now) + 1)
            for sec in sorted(self._open):
                self._hist.append((sec, _stamp(sec), self._finish(self._open[sec])))
            self._open = {}
            self._closed = closed
            self._due = closed + 1.0 + self.grace_s

    # ----------------------------------------------------------------------------------------------------- output
    def records(self, since=None, cam_id=None, zone_id=None):
        """The finished records, oldest first.

        since    unix seconds: the seconds that start at or after it. None: only the newest finished second, which
                 gives nothing when no camera delivered a frame in it
        cam_id   only this CamID
        zone_id  only this ZoneID
        """
        with self._lock:
            self._roll(self._clock())
            hist = self._hist
            if since is None:
                picked = [hist[-1]] if hist and hist[-1][0] == self._closed - 1 else []
            else:
                picked = [h for h in hist if h[0] >= since]
        cam_id = None if cam_id is None else str(cam_id)
        zone_id = None if zone_id is None else str(zone_id)
        out = []
        for _sec, stamp, rows in picked:
            for cam, zone, users, unknown in rows:
                if (cam_id is None or cam == cam_id) and (zone_id is None or zone == zone_id):
                    out.append({"CamID": cam, "ZoneID": zone, "Time_stamp": stamp, "Users": list(users),
                                "Unknown": unknown})
        return out

    # -------------------------------------------------------------------------------- internals (lock held by caller)
    def _roll(self, now):
        """Finish every second that ended `grace_s` or more before `now`, and drop the records that are too old."""
        closed = math.floor(now - self.grace_s - 1.0) + 1
        if closed <= self._closed:
            return
        self._closed = closed
        self._due = closed + 1.0 + self.grace_s
        hist = self._hist
        for sec in sorted(s for s in self._open if s < closed):
            hist.append((sec, _stamp(sec), self._finish(self._open.pop(sec))))
        oldest = closed - self.history_s
        while hist and hist[0][0] < oldest:
            hist.popleft()

    def _finish(self, cams):
        """The rows (CamID, ZoneID, Users, Unknown) of one second, by camera slot and then by zone."""
        rows = []
        names, gone = self._names, self._gone
        for cam in sorted(cams):
            cs = cams[cam]
            need = self.min_frames if cs.frames >= self.min_frames else 1
            seen = {}                           # zone -> [names in it, tracks with no name]
            for tr in cs.tracks.values():
                if tr[0] < need:
                    continue
                zone = _top(tr[2])
                z = seen.get(zone)
                if z is None:
                    z = seen[zone] = [set(), 0]
                label = None if tr[3] is None else _top(tr[3])
                if label is None or label in gone:
                    z[1] += 1
                else:
                    z[0].add(names.get(label) or "user_%d" % label)
            zones = set(cs.zones)
            zones.update(seen)                  # a zone somebody is in gets a record, defined or not
            if not cs.zones:
                zones.add(0)
            cam_id = self._cams.get(cam) or str(cam)
            for zone in sorted(zones):
                z = seen.get(zone)
                rows.append((cam_id, str(zone), tuple(sorted(z[0])) if z else (), z[1] if z else 0))
        return tuple(rows)
