"""One second of one camera, and the small helpers for counting in it."""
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
