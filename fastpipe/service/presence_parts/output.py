"""Output: a second is finished into rows, and the finished rows are returned as records."""
import math

from presence_parts.second import _stamp, _top


class OutputPart:
    """The part of Presence that finishes seconds and returns the records."""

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
