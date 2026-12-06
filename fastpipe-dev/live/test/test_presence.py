#!/usr/bin/env python3
"""Tests for fastpipe/service/presence.py. Made-up result lines and a clock the tests move by hand: no GPU, no network.

run: python3 test_presence.py
"""
import calendar
import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "fastpipe", "service"))
from presence import Presence  # noqa: E402

T0 = calendar.timegm((2026, 12, 3, 10, 15, 42))     # the start of a whole UTC second
STAMP0 = "2026-12-03T10:15:42Z"


class Clock:
    """A clock that stands still until a test moves it."""

    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        return self.t


def face(track, label=-1, zone=0, rec=None):
    """One entry of `b`: a box, then track, recognised, label, zone."""
    if rec is None:
        rec = 1 if label >= 0 else 0
    return [412.0, 188.5, 470.0, 262.0, track, rec, label, zone]


def line(cam, faces, ms=0.0, seq=0):
    """A result line as the pipeline prints it."""
    return json.dumps({"cam": cam, "seq": seq, "ms": ms, "det": 1, "b": faces}, separators=(",", ":"))


class Case(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.p = Presence(clock=self.clock)

    def second(self, sec, cam, frames):
        """Feed `frames` (one list of faces per frame) as the lines of one camera, spread over the second `sec`."""
        for k, faces in enumerate(frames):
            t = sec + (k + 0.5) / len(frames)
            self.clock.t = max(self.clock.t, t)
            self.assertTrue(self.p.feed(line(cam, faces, seq=k), t_recv=t))

    def finish(self, sec):
        """Move the clock to the moment the second `sec` is finished."""
        self.clock.t = max(self.clock.t, sec + 1 + self.p.grace_s)

    def one(self, sec, cam_id="0", zone_id="0"):
        """The single record of that second, camera and zone."""
        got = [r for r in self.p.records(since=sec, cam_id=cam_id, zone_id=zone_id)
               if r["Time_stamp"] == stamp(sec)]
        self.assertEqual(len(got), 1, got)
        return got[0]

    def zone_ids(self, sec, cam_id="0"):
        return [r["ZoneID"] for r in self.p.records(since=sec, cam_id=cam_id) if r["Time_stamp"] == stamp(sec)]


def stamp(sec):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(sec))


class TestRecord(Case):
    def test_format(self):
        self.second(T0, 0, [[face(7, 2), face(9)]] * 3)
        self.finish(T0)
        got = self.p.records()
        self.assertEqual(got, [{"CamID": "0", "ZoneID": "0", "Time_stamp": STAMP0, "Users": ["user_2"],
                                "Unknown": 1}])
        self.assertEqual(list(got[0]), ["CamID", "ZoneID", "Time_stamp", "Users", "Unknown"])
        self.assertEqual(json.loads(json.dumps(got)), got)

    def test_window_is_the_utc_second_of_capture(self):
        self.clock.t = T0 + 0.999
        self.p.feed(line(0, [face(1)]))                 # captured in T0
        self.clock.t = T0 + 1.0
        self.p.feed(line(0, [face(2), face(3)]))        # captured in T0 + 1
        self.finish(T0 + 1)
        got = self.p.records(since=T0)
        self.assertEqual([(r["Time_stamp"], r["Unknown"]) for r in got], [(stamp(T0), 1), (stamp(T0 + 1), 2)])

    def test_a_returned_record_is_a_copy(self):
        self.second(T0, 0, [[face(7, 2)]] * 2)
        self.finish(T0)
        self.p.records()[0]["Users"].append("x")
        self.assertEqual(self.p.records()[0]["Users"], ["user_2"])

    def test_dict_and_bytes_lines(self):
        self.clock.t = T0 + 0.5
        self.assertTrue(self.p.feed({"cam": 0, "seq": 1, "ms": 10.0, "det": 1, "b": [face(7, 2)]}))
        self.assertTrue(self.p.feed(line(0, [face(7, 2)]).encode()))
        self.assertTrue(self.p.feed({"cam": 1, "b": []}))                   # no `ms`: taken as 0
        self.finish(T0)
        self.assertEqual(self.one(T0)["Users"], ["user_2"])
        self.assertEqual(self.one(T0, cam_id="1")["Unknown"], 0)


class TestTime(Case):
    def test_not_returned_before_the_grace_is_over(self):
        self.second(T0, 0, [[face(1)]] * 2)
        self.clock.t = T0 + 1 + 2.0 - 0.001
        self.assertEqual(self.p.records(), [])
        self.assertEqual(self.p.records(since=0), [])
        self.clock.t = T0 + 1 + 2.0
        self.assertEqual(len(self.p.records()), 1)
        self.assertEqual(len(self.p.records(since=0)), 1)

    def test_grace_can_be_set(self):
        self.p = Presence(grace_s=0.5, clock=self.clock)
        self.second(T0, 0, [[face(1)]] * 2)
        self.clock.t = T0 + 1.49
        self.assertEqual(self.p.records(), [])
        self.clock.t = T0 + 1.5
        self.assertEqual(len(self.p.records()), 1)

    def test_late_line_lands_in_the_second_it_was_captured_in(self):
        self.second(T0, 0, [[face(1)]])
        # two lines that arrive 1.3 s after their second ended: captured 1.6 s and 1.5 s before they arrive
        self.clock.t = T0 + 2.3
        self.assertTrue(self.p.feed(line(0, [face(1), face(2)], ms=1600.0)))
        self.assertTrue(self.p.feed(line(0, [face(2)], ms=1500.0)))
        self.finish(T0 + 2)
        got = self.p.records(since=T0)
        self.assertEqual([r["Time_stamp"] for r in got], [stamp(T0)])       # nothing was put in T0 + 2
        self.assertEqual(got[0]["Unknown"], 2)                              # tracks 1 and 2, each in 2 of 3 frames

    def test_t_recv_is_used_instead_of_the_clock(self):
        self.clock.t = T0 + 1.9
        self.assertTrue(self.p.feed(line(0, [face(1)], ms=200.0), t_recv=T0 + 1.1))     # captured at T0 + 0.9
        self.finish(T0 + 1)
        self.assertEqual([r["Time_stamp"] for r in self.p.records(since=T0)], [stamp(T0)])

    def test_t_recv_ahead_of_the_clock_is_taken_as_now(self):
        self.clock.t = T0 + 0.5
        self.assertTrue(self.p.feed(line(0, [face(1)]), t_recv=T0 + 500))
        self.finish(T0)
        self.assertEqual([r["Time_stamp"] for r in self.p.records(since=0)], [stamp(T0)])

    def test_line_after_the_grace_is_dropped(self):
        self.second(T0, 0, [[face(1)]] * 2)
        self.clock.t = T0 + 3.0                         # T0 is finished now, even though nobody has asked yet
        self.assertFalse(self.p.feed(line(0, [face(5), face(6)], ms=2500.0)))
        self.assertEqual(self.p.late, 1)
        self.assertEqual(self.one(T0)["Unknown"], 1)
        self.clock.t = T0 + 2.999 + 1                   # T0 + 1 is still open: a line 2.9 s late gets in
        self.assertTrue(self.p.feed(line(0, [face(5)], ms=2900.0)))
        self.assertEqual(self.p.late, 1)

    def test_clock_stepping_back_does_not_reopen_a_finished_second(self):
        self.second(T0, 0, [[face(1)]] * 2)
        self.finish(T0)
        self.assertEqual(len(self.p.records(since=T0)), 1)
        self.clock.t = T0 + 0.5                         # the wall clock was set back
        self.assertFalse(self.p.feed(line(0, [face(2)])))
        self.clock.t = T0 + 10
        got = self.p.records(since=T0)
        self.assertEqual([(r["Time_stamp"], r["Unknown"]) for r in got], [(stamp(T0), 1)])


class TestPresent(Case):
    def test_needs_min_frames(self):
        frames = [[face(1)] for _ in range(10)]
        frames[3] = [face(1), face(2)]                                      # track 2: one frame of ten
        frames[4] = [face(1), face(3, 4)]
        frames[8] = [face(1), face(3, 4)]                                   # track 3: two frames of ten
        self.second(T0, 0, frames)
        self.finish(T0)
        self.assertEqual(self.one(T0), {"CamID": "0", "ZoneID": "0", "Time_stamp": STAMP0, "Users": ["user_4"],
                                        "Unknown": 1})

    def test_one_appearance_is_enough_when_the_camera_sent_fewer_frames(self):
        self.second(T0, 0, [[face(1), face(2, 3)]])                         # one frame in the whole second
        self.finish(T0)
        r = self.one(T0)
        self.assertEqual((r["Users"], r["Unknown"]), (["user_3"], 1))

    def test_min_frames_can_be_set(self):
        self.p = Presence(min_frames=3, clock=self.clock)
        self.second(T0, 0, [[face(1), face(2)], [face(1), face(2)], [face(1)], []])
        self.second(T0 + 1, 0, [[face(8)], [face(9)]])                      # 2 frames < 3: one appearance is enough
        self.finish(T0 + 1)
        self.assertEqual(self.one(T0)["Unknown"], 1)
        self.assertEqual(self.one(T0 + 1)["Unknown"], 2)

    def test_same_track_twice_in_one_frame_counts_once(self):
        self.second(T0, 0, [[face(1), face(1)], [], [], []])
        self.finish(T0)
        self.assertEqual(self.one(T0)["Unknown"], 0)

    def test_track_ids_are_per_camera(self):
        self.second(T0, 0, [[face(7, 2)]] * 2)
        self.second(T0, 1, [[face(7)]] * 2)
        self.finish(T0)
        self.assertEqual((self.one(T0)["Users"], self.one(T0)["Unknown"]), (["user_2"], 0))
        self.assertEqual((self.one(T0, cam_id="1")["Users"], self.one(T0, cam_id="1")["Unknown"]), ([], 1))


class TestUser(Case):
    def test_name_that_flickers_is_still_the_user(self):
        frames = [[face(7, -1, rec=1)] for _ in range(30)]
        for k in (4, 5, 6):
            frames[k] = [face(7, 2)]                                        # named in 3 frames of 30
        self.second(T0, 0, frames)
        self.finish(T0)
        r = self.one(T0)
        self.assertEqual((r["Users"], r["Unknown"]), (["user_2"], 0))

    def test_never_named_is_unknown(self):
        self.second(T0, 0, [[face(7, -1, rec=0)], [face(7, -1, rec=1)], [face(7, -1, rec=1)]])
        self.finish(T0)
        r = self.one(T0)
        self.assertEqual((r["Users"], r["Unknown"]), ([], 1))

    def test_label_counts_whatever_the_recognised_flag_says(self):
        self.second(T0, 0, [[face(7, 2, rec=0)]] * 2)
        self.finish(T0)
        self.assertEqual(self.one(T0)["Users"], ["user_2"])

    def test_most_frequent_label_wins(self):
        self.second(T0, 0, [[face(7, 2)]] * 3 + [[face(7, 5)]] * 4 + [[face(7)]] * 6)
        self.finish(T0)
        self.assertEqual(self.one(T0)["Users"], ["user_5"])

    def test_label_tie_goes_to_the_latest(self):
        self.second(T0, 0, [[face(7, 5)], [face(7, 2)], [face(7, 5)], [face(7, 2)], [face(7)]])
        self.second(T0 + 1, 0, [[face(7, 2)], [face(7, 5)], [face(7, 2)], [face(7, 5)], [face(7)]])
        self.finish(T0 + 1)
        self.assertEqual(self.one(T0)["Users"], ["user_2"])
        self.assertEqual(self.one(T0 + 1)["Users"], ["user_5"])

    def test_two_tracks_of_one_person_give_one_user(self):
        self.second(T0, 0, [[face(7, 2), face(9, 2), face(11)]] * 3)
        self.finish(T0)
        r = self.one(T0)
        self.assertEqual((r["Users"], r["Unknown"]), (["user_2"], 1))

    def test_one_person_in_two_zones_is_in_both(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, 2, zone=1), face(9, 2, zone=2)]] * 3)
        self.finish(T0)
        self.assertEqual(self.one(T0, zone_id="1")["Users"], ["user_2"])
        self.assertEqual(self.one(T0, zone_id="2")["Users"], ["user_2"])

    def test_names_are_unique_and_sorted(self):
        self.p.set_name(2, "zoe")
        self.p.set_name(5, "adam")
        self.p.set_name(6, "adam")                                          # two gallery rows of one person
        self.second(T0, 0, [[face(1, 2), face(2, 5), face(3, 6), face(4, 11), face(5, 3)]] * 2)
        self.finish(T0)
        self.assertEqual(self.one(T0)["Users"], ["adam", "user_11", "user_3", "zoe"])

    def test_name_and_cam_id_can_be_taken_back(self):
        self.p.set_name(2, "zoe")
        self.p.set_camera(0, "door")
        self.p.set_name(2, None)
        self.p.set_camera(0, None)
        self.second(T0, 0, [[face(1, 2)]] * 2)
        self.finish(T0)
        self.assertEqual(self.one(T0, cam_id="0")["Users"], ["user_2"])

    def test_a_dropped_row_is_a_face_with_no_name(self):
        self.p.set_name(2, "zoe")
        self.p.drop(2)                                  # forgotten: tracks carry the label a little longer
        self.second(T0, 0, [[face(1, 2), face(2, 5)]] * 2)
        self.finish(T0)
        self.assertEqual((self.one(T0)["Users"], self.one(T0)["Unknown"]), (["user_5"], 1))
        self.p.drop(2, False)                           # a face is stored in the row again, with no name
        self.second(T0 + 3, 0, [[face(1, 2)]] * 2)
        self.finish(T0 + 3)
        self.assertEqual(self.p.records(since=T0 + 3)[0]["Users"], ["user_2"])
        self.p.drop(2)
        self.p.set_name(2, "adam")                      # or with a name
        self.second(T0 + 6, 0, [[face(1, 2)]] * 2)
        self.finish(T0 + 6)
        self.assertEqual(self.p.records(since=T0 + 6)[0]["Users"], ["adam"])

    def test_settings_do_not_rewrite_finished_seconds(self):
        self.second(T0, 0, [[face(1, 2)]] * 2)
        self.finish(T0)                                 # finished by the clock, though nobody has asked yet
        self.p.set_name(2, "zoe")
        self.p.set_camera(0, "door")
        self.second(T0 + 3, 0, [[face(1, 2)]] * 2)
        self.finish(T0 + 3)
        got = self.p.records(since=T0)
        self.assertEqual([(r["CamID"], r["Users"]) for r in got], [("0", ["user_2"]), ("door", ["zoe"])])


class TestZones(Case):
    def test_camera_without_zones_gets_one_record(self):
        self.second(T0, 0, [[], []])
        self.second(T0 + 1, 0, [[face(1), face(2, 3)]] * 2)
        self.finish(T0 + 1)
        got = self.p.records(since=T0)
        self.assertEqual([(r["ZoneID"], r["Users"], r["Unknown"]) for r in got],
                         [("0", [], 0), ("0", ["user_3"], 1)])

    def test_one_record_per_defined_zone(self):
        self.p.set_zones(0, [{"id": 3, "pts": [[0, 0], [1, 0], [1, 1]]}, {"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, 4, zone=2), face(8, zone=2)]] * 3)
        self.finish(T0)
        got = self.p.records(since=T0)
        self.assertEqual([(r["ZoneID"], r["Users"], r["Unknown"]) for r in got],
                         [("1", [], 0), ("2", ["user_4"], 1), ("3", [], 0)])

    def test_zone_0_only_when_somebody_is_outside_every_zone(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[], []])                                        # nobody at all
        self.second(T0 + 1, 0, [[face(7, zone=1)]] * 2)                     # somebody, inside a zone
        self.second(T0 + 2, 0, [[face(7, zone=1), face(8, 5, zone=0)]] * 2)  # and somebody outside
        self.finish(T0 + 2)
        self.assertEqual(self.zone_ids(T0), ["1", "2"])
        self.assertEqual(self.zone_ids(T0 + 1), ["1", "2"])
        self.assertEqual(self.zone_ids(T0 + 2), ["0", "1", "2"])
        self.assertEqual(self.one(T0 + 2, zone_id="0")["Users"], ["user_5"])
        self.assertEqual(self.one(T0, zone_id="1")["Unknown"], 0)

    def test_zones_are_per_camera(self):
        self.p.set_zones(1, [{"id": 4}])
        self.second(T0, 0, [[face(1)]] * 2)
        self.second(T0, 1, [[face(1, zone=4)]] * 2)
        self.finish(T0)
        self.assertEqual(self.zone_ids(T0, "0"), ["0"])
        self.assertEqual(self.zone_ids(T0, "1"), ["4"])

    def test_zone_is_the_one_the_track_was_in_most(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, zone=1)]] * 3 + [[face(7, zone=2)]] * 2)
        self.finish(T0)
        self.assertEqual(self.one(T0, zone_id="1")["Unknown"], 1)
        self.assertEqual(self.one(T0, zone_id="2")["Unknown"], 0)

    def test_zone_tie_goes_to_the_latest(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, zone=1)], [face(7, zone=1)], [face(7, zone=2)], [face(7, zone=2)]])
        self.second(T0 + 1, 0, [[face(7, zone=2)], [face(7, zone=1)], [face(7, zone=2)], [face(7, zone=1)]])
        self.finish(T0 + 1)
        self.assertEqual(self.one(T0, zone_id="2")["Unknown"], 1)
        self.assertEqual(self.one(T0, zone_id="1")["Unknown"], 0)
        self.assertEqual(self.one(T0 + 1, zone_id="1")["Unknown"], 1)
        self.assertEqual(self.one(T0 + 1, zone_id="2")["Unknown"], 0)

    def test_zones_redefined_mid_run(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, 4, zone=1)]] * 6)
        # T0 + 1: the zones change after two of six frames, and the new ids show up in the lines from then on
        for k in range(6):
            if k == 2:
                self.p.set_zones(0, [{"id": 3}])
            t = T0 + 1 + (k + 0.5) / 6
            self.clock.t = t
            self.p.feed(line(0, [face(7, 4, zone=1 if k < 2 else 3)]), t_recv=t)
        self.second(T0 + 2, 0, [[]] * 6)
        self.finish(T0 + 2)
        self.assertEqual(self.zone_ids(T0), ["1", "2"])                     # the old list, although it is gone now
        self.assertEqual(self.zone_ids(T0 + 1), ["3"])
        self.assertEqual(self.one(T0 + 1, zone_id="3")["Users"], ["user_4"])
        self.assertEqual(self.zone_ids(T0 + 2), ["3"])

    def test_somebody_in_a_zone_that_is_not_defined_still_gets_a_record(self):
        self.p.set_zones(0, [{"id": 1}])
        # the zones change at the very end of the second: the track spent most of it in the old zone 9
        self.second(T0, 0, [[face(7, 4, zone=9)]] * 5 + [[face(7, 4, zone=1)]])
        self.second(T0, 1, [[face(5, zone=6)]] * 2)                         # a camera whose zones were never given
        self.finish(T0)
        self.assertEqual(self.zone_ids(T0, "0"), ["1", "9"])
        self.assertEqual(self.one(T0, zone_id="9")["Users"], ["user_4"])
        self.assertEqual(self.zone_ids(T0, "1"), ["0", "6"])

    def test_zones_cleared(self):
        self.p.set_zones(0, [{"id": 1}, {"id": 2}])
        self.second(T0, 0, [[face(7, zone=1)]] * 2)
        self.p.set_zones(0, [])
        self.second(T0 + 1, 0, [[face(7, zone=0)]] * 2)
        self.finish(T0 + 1)
        self.assertEqual(self.zone_ids(T0), ["1", "2"])
        self.assertEqual(self.zone_ids(T0 + 1), ["0"])

    def test_bad_zone_lists_do_not_raise(self):
        self.p.set_zones(0, [{"id": 2}, {"id": 2}, {"id": "7"}, {"id": 0}, {"id": -3}, {"pts": []}, {"id": None},
                             {"id": "x"}, 5, None, "id"])
        self.p.set_zones(1, None)
        self.p.set_zones(2, 7)
        self.second(T0, 0, [[]])
        self.second(T0, 1, [[]])
        self.finish(T0)
        self.assertEqual(self.zone_ids(T0, "0"), ["2", "7"])
        self.assertEqual(self.zone_ids(T0, "1"), ["0"])


class TestCameras(Case):
    def test_camera_that_stops_gets_no_record(self):
        self.second(T0, 0, [[face(1)]] * 2)
        self.second(T0, 1, [[face(1)]] * 2)
        self.second(T0 + 1, 0, [[]] * 2)                                    # camera 1 sent nothing; camera 0 is empty
        self.second(T0 + 3, 0, [[face(1)]] * 2)                             # nobody sent anything in T0 + 2
        self.finish(T0 + 3)
        got = self.p.records(since=T0)
        self.assertEqual([(r["Time_stamp"], r["CamID"], r["Unknown"]) for r in got],
                         [(stamp(T0), "0", 1), (stamp(T0), "1", 1), (stamp(T0 + 1), "0", 0),
                          (stamp(T0 + 3), "0", 1)])

    def test_cam_id(self):
        self.p.set_camera(1, "gate-north")
        self.second(T0, 0, [[face(1)]] * 2)
        self.second(T0, 1, [[face(1)]] * 2)
        self.finish(T0)
        self.assertEqual([r["CamID"] for r in self.p.records()], ["0", "gate-north"])


class TestRecords(Case):
    def feed_five(self):
        self.p.set_zones(1, [{"id": 1}, {"id": 2}])
        for s in range(5):
            self.second(T0 + s, 0, [[face(1, s)]] * 2)
            self.second(T0 + s, 1, [[face(1, s, zone=2)]] * 2)
        self.finish(T0 + 4)

    def test_default_is_the_newest_finished_second(self):
        self.feed_five()
        got = self.p.records()
        self.assertEqual({r["Time_stamp"] for r in got}, {stamp(T0 + 4)})
        self.assertEqual([(r["CamID"], r["ZoneID"]) for r in got], [("0", "0"), ("1", "1"), ("1", "2")])
        self.clock.t += 1                               # one second on, no camera delivered in the newest second
        self.assertEqual(self.p.records(), [])
        self.assertEqual(len(self.p.records(since=T0)), 15)

    def test_since(self):
        self.feed_five()
        self.assertEqual(len(self.p.records(since=0)), 15)
        got = self.p.records(since=T0 + 3)
        self.assertEqual(sorted({r["Time_stamp"] for r in got}), [stamp(T0 + 3), stamp(T0 + 4)])
        self.assertEqual(len(self.p.records(since=T0 + 3.5)), 3)            # only seconds that start at or after it
        self.assertEqual(self.p.records(since=T0 + 5), [])

    def test_oldest_first(self):
        self.feed_five()
        stamps = [r["Time_stamp"] for r in self.p.records(since=0)]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(stamps[0], stamp(T0))

    def test_filters(self):
        self.feed_five()
        self.p.set_camera(0, "door")
        self.second(T0 + 5, 0, [[face(1, 9)]] * 2)
        self.finish(T0 + 5)
        self.assertEqual({r["CamID"] for r in self.p.records(since=0, cam_id="1")}, {"1"})
        self.assertEqual(len(self.p.records(since=0, cam_id="1")), 10)
        self.assertEqual(len(self.p.records(since=0, cam_id=1)), 10)        # a number is compared as its string
        self.assertEqual(len(self.p.records(since=0, zone_id="2")), 5)
        self.assertEqual(len(self.p.records(since=0, zone_id=0)), 6)
        self.assertEqual(len(self.p.records(since=0, cam_id="1", zone_id="1")), 5)
        self.assertEqual(self.p.records(since=0, cam_id="0", zone_id="2"), [])
        self.assertEqual(self.p.records(since=0, cam_id="nobody"), [])
        self.assertEqual(self.p.records(cam_id="door"),
                         [{"CamID": "door", "ZoneID": "0", "Time_stamp": stamp(T0 + 5), "Users": ["user_9"],
                           "Unknown": 0}])

    def test_history_is_trimmed(self):
        self.p = Presence(history_s=5, clock=self.clock)
        for s in range(40):
            self.second(T0 + s, 0, [[face(1)]] * 2)
            self.assertLessEqual(len(self.p._open), 4)                      # only the seconds still in their grace
        self.finish(T0 + 39)
        got = self.p.records(since=0)
        self.assertEqual([r["Time_stamp"] for r in got], [stamp(T0 + s) for s in range(35, 40)])
        self.clock.t += 1000                            # nothing fed for a long time: all of it is too old
        self.assertEqual(self.p.records(since=0), [])
        self.assertEqual(len(self.p._hist), 0)

    def test_reset_forgets_everything(self):
        self.p.set_camera(0, "door")
        self.p.set_name(2, "zoe")
        self.p.set_zones(0, [{"id": 1}])
        self.second(T0, 0, [[face(1, 2, zone=1)]] * 2)
        self.second(T0 + 2, 0, [[face(1, 2, zone=1)]] * 2)                  # still open at the reset
        self.finish(T0)
        self.clock.t = T0 + 3.5
        self.assertFalse(self.p.feed(line(0, [], ms=3400.0)))
        self.assertEqual(self.p.late, 1)
        self.assertEqual(len(self.p.records(since=0)), 1)
        self.p.reset()
        self.assertEqual(self.p.late, 0)
        self.finish(T0 + 2)
        self.assertEqual(self.p.records(since=0), [])
        self.second(T0 + 6, 0, [[face(1, 2)]] * 2)
        self.finish(T0 + 6)
        self.assertEqual(self.p.records(since=0), [{"CamID": "0", "ZoneID": "0", "Time_stamp": stamp(T0 + 6),
                                                    "Users": ["user_2"], "Unknown": 0}])


class TestBadInput(Case):
    def test_ignored_without_raising(self):
        self.clock.t = T0 + 0.5
        bad = [
            "", " ", "not json", "{", '{"cam":0,"seq":1,"ms":2.0,"det":1,"b":[[1,2,3,4,7,1,2', "[]", "null", "123",
            '"cam"', "[" * 100000,
            '{"event":"ready","cams":2,"w":1280,"h":720,"fps":30,"detect_fps":10}',
            '{"event":"enrolled","cam":0,"track":7,"label":2}',
            '{"event":"log","line":"x"}',
            '{"event":"x","cam":0,"ms":1.0,"b":[]}',
            '{"seq":1,"ms":1.0,"b":[]}',                # no cam
            '{"cam":0,"seq":1,"ms":1.0}',               # no b
            '{"cam":"0","ms":1.0,"b":[]}', '{"cam":0.5,"ms":1.0,"b":[]}', '{"cam":-1,"ms":1.0,"b":[]}',
            '{"cam":true,"ms":1.0,"b":[]}', '{"cam":null,"ms":1.0,"b":[]}',
            '{"cam":0,"ms":"1","b":[]}', '{"cam":0,"ms":null,"b":[]}', '{"cam":0,"ms":NaN,"b":[]}',
            '{"cam":0,"ms":1e999,"b":[]}', '{"cam":0,"ms":-Infinity,"b":[]}',
            '{"cam":0,"ms":1' + "0" * 400 + ',"b":[]}',     # a whole number too large for a float
            '{"cam":0,"ms":1.0,"b":5}', '{"cam":0,"ms":1.0,"b":"[]"}', '{"cam":0,"ms":1.0,"b":{"4":1}}',
            None, 5, 1.5, True, [], (), object(), b"\xff\xfe\x00", b"", bytearray(b"{"),
            {}, {"event": "ready"}, {"cam": "0", "b": []}, {"cam": 0}, {"cam": 0, "b": None},
            {"cam": 0, "ms": [], "b": []},
        ]
        for x in bad:
            self.assertFalse(self.p.feed(x), repr(x)[:60])
        self.finish(T0)
        self.assertEqual(self.p.records(since=0), [])
        self.assertEqual(self.p.late, 0)

    def test_bad_faces_are_skipped_and_the_frame_still_counts(self):
        bad_faces = [[1, 2, 3], [], "abcdefghij", None, 7, {"4": 1}, [0, 0, 1, 1, "8", 1, 2, 0],
                     [0, 0, 1, 1, 9, 1, 2.5, 0], [0, 0, 1, 1, 10, 1, 2, None], [0, 0, 1, 1, True, 1, 2, 0],
                     [0, 0, 1, 1, 11.0, 1, 2, 0]]
        self.second(T0, 0, [bad_faces + [face(7, 2)], bad_faces, [face(7, 2)], [face(3)]])
        self.finish(T0)
        r = self.one(T0)
        self.assertEqual((r["Users"], r["Unknown"]), (["user_2"], 0))       # 4 frames, so track 3 (one frame) is out

    def test_odd_values_in_a_good_line(self):
        self.clock.t = T0 + 0.5
        self.assertTrue(self.p.feed(line(0, [face(1, zone=-4), face(2, 2, zone=0)], ms=-50.0)))    # ms below 0: as 0
        self.assertTrue(self.p.feed('{"cam":0,"b":[[0,0,1,1,1,0,-1,-4,99,98],[0,0,1,1,2,1,2,0]],"extra":1}'))
        self.finish(T0)
        self.assertEqual(self.p.records(since=0), [{"CamID": "0", "ZoneID": "0", "Time_stamp": STAMP0,
                                                    "Users": ["user_2"], "Unknown": 1}])


class TestFinishOpen(Case):
    """finish_open: the camera list changed, so a slot means another camera from here on."""

    def test_open_seconds_keep_the_camera_they_were_fed_for(self):
        self.p.set_camera(0, "gate")
        self.p.set_camera(1, "lobby")
        self.second(T0, 0, [[face(1)]] * 3)
        self.finish(T0)
        self.second(T0 + 3, 1, [[face(5)]] * 3)                 # still open: its grace has not run out
        self.assertEqual(self.p.records(since=T0 + 3), [])
        self.p.finish_open()
        self.p.set_camera(0, "lobby")                           # the list lost its first camera
        self.p.set_camera(1, None)
        self.assertEqual(self.one(T0, "gate")["Unknown"], 1)    # what was finished before stays
        self.assertEqual(self.one(T0 + 3, "lobby")["Unknown"], 1)
        self.assertFalse(self.p.feed(line(1, [face(5)]), t_recv=T0 + 3.9))      # a late line of the old camera
        self.second(T0 + 4, 0, [[face(9)]] * 3)                 # the new slot 0 counts from the next second on
        self.finish(T0 + 4)
        self.assertEqual(self.one(T0 + 4, "lobby")["Unknown"], 1)
        self.assertEqual([r["CamID"] for r in self.p.records(since=T0)], ["gate", "lobby", "lobby"])

    def test_nothing_open(self):
        self.p.finish_open()
        self.assertEqual(self.p.records(since=0), [])
        self.second(T0 + 1, 0, [[face(1)]] * 3)
        self.finish(T0 + 1)
        self.assertEqual(self.one(T0 + 1)["Unknown"], 1)


class TestThreads(unittest.TestCase):
    def test_feed_while_others_read_and_set(self):
        clock = Clock(T0)
        p = Presence(clock=clock, history_s=20)
        errors, done = [], threading.Event()

        def feeder():
            try:
                for k in range(40 * 30):                # 40 seconds, 4 cameras at 30 frames a second
                    t = T0 + k / 30.0
                    clock.t = t
                    for cam in range(4):
                        p.feed(line(cam, [face(1, 2, zone=1), face(2, zone=k % 3)], ms=20.0, seq=k), t_recv=t)
            except Exception as e:                      # noqa: BLE001
                errors.append(e)
            finally:
                done.set()

        def reader():
            try:
                while not done.is_set():
                    for r in p.records(since=0):
                        if set(r) != {"CamID", "ZoneID", "Time_stamp", "Users", "Unknown"}:
                            raise AssertionError(r)
                    p.records()
                    p.records(since=clock.t - 5, cam_id="1", zone_id="1")
            except Exception as e:                      # noqa: BLE001
                errors.append(e)

        def setter():
            try:
                n = 0
                while not done.is_set():
                    n += 1
                    p.set_zones(n % 4, [{"id": 1}, {"id": 2}] if n % 2 else [])
                    p.set_name(2, "zoe" if n % 3 else None)
                    p.set_camera(3, "cam-three")
            except Exception as e:                      # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=f) for f in (feeder, reader, reader, setter)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)
        self.assertFalse(any(th.is_alive() for th in threads))
        self.assertEqual(errors, [])
        clock.t = T0 + 40 + 2                           # the last second fed, T0 + 39, has just finished
        got = p.records(since=0)
        keys = [(r["Time_stamp"], r["CamID"], r["ZoneID"]) for r in got]
        self.assertEqual(len(keys), len(set(keys)))                         # no second is reported twice
        stamps = [r["Time_stamp"] for r in got]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(len(set(stamps)), 20)                              # history_s
        self.assertEqual(p.late, 0)
        for r in got:
            if r["ZoneID"] == "1":
                self.assertIn(r["Users"], (["user_2"], ["zoe"]))


class TestRealClock(unittest.TestCase):
    def test_default_clock_is_the_wall_clock(self):
        p = Presence(grace_s=0.1)
        t = time.time()
        self.assertTrue(p.feed(line(0, [face(7, 2)], ms=5.0), t_recv=t))
        self.assertTrue(p.feed(line(0, [face(7, 2)], ms=5.0), t_recv=t))
        self.assertEqual(p.records(since=t - 10), [])
        got, give_up = [], time.time() + 5
        while not got and time.time() < give_up:        # at most 1.1 s: the rest of the second, then the grace
            time.sleep(0.05)
            got = p.records(since=t - 10)
        self.assertEqual(got, [{"CamID": "0", "ZoneID": "0", "Time_stamp": stamp(int(t - 0.005)),
                                "Users": ["user_2"], "Unknown": 0}])


class TestSpeed(unittest.TestCase):
    def run_feed(self, faces_per_line, cams=64, fps=30, seconds=6):
        """Feed `seconds` of `cams` cameras at `fps`. Returns, in ms, the mean time of one feed() and the time of
        the one feed() a second that also finishes a second for every camera."""
        clock = Clock(T0)
        p = Presence(clock=clock)
        for cam in range(0, cams, 2):
            p.set_zones(cam, [{"id": 1}, {"id": 2}, {"id": 3}])
        lines = [line(cam, [face(1 + j, j if j % 4 == 0 else -1, zone=j % 4) for j in range(faces_per_line)],
                      ms=21.4, seq=7) for cam in range(cams)]
        total, n, slowest = 0.0, 0, []                  # slowest: the slowest feed() of each second fed
        for k in range(seconds * fps):
            t = T0 + (k + 1) / float(fps)
            clock.t = t
            if k % fps == 0:
                slowest.append(0.0)
            for s in lines:
                t0 = time.perf_counter()
                p.feed(s, t)
                dt = time.perf_counter() - t0
                total += dt
                n += 1
                if dt > slowest[-1]:
                    slowest[-1] = dt
        clock.t = T0 + seconds + 3
        self.assertEqual(len({r["Time_stamp"] for r in p.records(since=0)}), seconds)
        self.assertEqual(p.late, 0)
        # from the third second on, each second fed holds one such call; the least of them leaves out machine noise
        return 1000.0 * total / n, 1000.0 * min(slowest[2:])

    def test_feed_is_fast(self):
        # 64 cameras x 30 lines a second leaves 0.52 ms per line. The limits are loose so a slow machine passes.
        mean, finishing = self.run_feed(faces_per_line=5)
        print("\nfeed, 64 cameras x 30 fps,  5 faces a line: mean %.4f ms; the call that finishes a second %.3f ms"
              % (mean, finishing))
        self.assertLess(mean, 0.1)
        self.assertLess(finishing, 10.0)
        mean, finishing = self.run_feed(faces_per_line=64, seconds=5)
        print("feed, 64 cameras x 30 fps, 64 faces a line: mean %.4f ms; the call that finishes a second %.3f ms"
              % (mean, finishing))
        self.assertLess(mean, 0.5)
        self.assertLess(finishing, 20.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
