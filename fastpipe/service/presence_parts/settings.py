"""What is set from outside: camera ids, zones and names. They apply to the seconds that finish afterwards."""
import math

from presence_parts.second import _stamp


class SettingsPart:
    """The part of Presence that is told the camera ids, zones and names."""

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
