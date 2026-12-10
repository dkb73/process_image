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
import threading
import time
from collections import deque

from presence_parts.feed import FeedPart
from presence_parts.output import OutputPart
from presence_parts.second import _NEVER
from presence_parts.settings import SettingsPart


class Presence(FeedPart, SettingsPart, OutputPart):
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
