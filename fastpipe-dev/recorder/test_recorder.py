#!/usr/bin/env python3
"""Tests for fastpipe/recorder (recorder.py and the migrations) against a real PostgreSQL, with made-up presence records: no GPU, no
bridge.

Each test works in a schema of its own (test_<number>) and drops it at the end, so the database's own tables are
not touched. The roles fp_recorder and fp_app belong to the whole server and stay. Connect as a superuser.

run: REC_DB=postgresql://postgres:postgres@127.0.0.1:5432/fastpipe python3 test_recorder.py
"""
import os
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone

import psycopg

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fastpipe", "recorder"))
import migrate  # noqa: E402
import recorder  # noqa: E402

DB = os.environ.get("REC_DB", "postgresql://postgres:postgres@127.0.0.1:5432/fastpipe")
T0 = 1796292000         # 2026-12-03T10:00:00Z


def rec(sec, cam="gate", zone="0", users=(), unknown=0):
    stamp = (datetime(1970, 1, 1) + timedelta(seconds=T0 + sec)).isoformat() + "Z"
    return {"CamID": cam, "ZoneID": zone, "Time_stamp": stamp, "Users": list(users), "Unknown": unknown}


def at(sec):
    return datetime.fromtimestamp(T0 + sec, timezone.utc)


class FoldTest(unittest.TestCase):
    """recorder.fold: no database."""

    def test_a_batch_is_one_piece_per_person_and_place(self):
        batch = [rec(s, users=["E1", "E2"], unknown=1 + s % 2) for s in range(5)] + [rec(30, users=["E1"]), {"x": 1}]
        known, unknown, newest = recorder.fold(batch, timedelta(seconds=10))
        self.assertEqual(sorted(known), [("E1", "gate", 0, at(0), at(4)), ("E1", "gate", 0, at(30), at(30)),
                                         ("E2", "gate", 0, at(0), at(4))])
        self.assertEqual(unknown, [("gate", 0, at(0), at(4), 2)])
        self.assertEqual(newest, at(30))
        self.assertEqual(recorder.fold([], timedelta(seconds=10)), ([], [], None))

    def test_the_gap_is_counted_from_the_end_of_the_second_before(self):
        def pieces(*secs):
            return len(recorder.fold([rec(s, users=["E1"]) for s in secs], timedelta(seconds=10))[0])
        self.assertEqual(pieces(0, 11), 1)      # the stay ends at second 1; second 11 starts 10 s after that
        self.assertEqual(pieces(0, 12), 2)


class RecorderTest(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(DB)
        self.schema = f"test_{os.getpid()}"
        self.conn.execute(f"CREATE SCHEMA {self.schema}")
        self.conn.execute(f"SET search_path TO {self.schema}")
        self.conn.execute("SET timezone TO 'UTC'")
        self.conn.commit()                  # so that a rollback in a test does not undo the two settings
        self.assertEqual(migrate.apply(self.conn), ["001_init.sql", "002_faces.sql", "003_person_search.sql", "004_person_name.sql"])
        self.r = recorder.Recorder(self.conn, gap_s=10)

    def tearDown(self):
        self.conn.rollback()
        self.conn.execute("RESET ROLE")
        self.conn.execute(f"DROP SCHEMA {self.schema} CASCADE")
        self.conn.commit()
        self.conn.close()

    def rows(self, sql):
        return self.conn.execute(sql).fetchall()

    def stays(self):
        return [(e, int(a.timestamp()) - T0, int(b.timestamp()) - T0) for e, a, b in self.rows(
            "SELECT p.employee_id, s.first_seen, s.last_seen FROM sightings s JOIN people p ON p.id = s.person_id "
            "ORDER BY s.first_seen, p.employee_id")]

    def refused(self, role, statements):
        """Every statement must be refused for `role`."""
        for sql in statements:
            self.conn.execute(f"SET ROLE {role}")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=sql):
                self.conn.execute(sql)
            self.conn.rollback()            # also undoes SET ROLE

    # ------------------------------------------------------------------------------------------------- stays
    def test_consecutive_seconds_are_one_stay(self):
        self.r.store([rec(s, users=["E1"]) for s in range(5)])
        self.assertEqual(self.stays(), [("E1", 0, 5)])

    def test_a_short_absence_does_not_split_the_stay(self):
        self.r.store([rec(0, users=["E1"]), rec(1), rec(9, users=["E1"])])
        self.assertEqual(self.stays(), [("E1", 0, 10)])

    def test_a_long_absence_starts_a_new_stay(self):
        self.r.store([rec(0, users=["E1"]), rec(30, users=["E1"])])
        self.assertEqual(self.stays(), [("E1", 0, 1), ("E1", 30, 31)])

    def test_cameras_regions_and_people_are_kept_apart(self):
        self.r.store([rec(0, users=["E1", "E2"]), rec(1, cam="lobby", users=["E1"]), rec(2, zone="3", users=["E1"])])
        self.assertEqual(self.stays(), [("E1", 0, 1), ("E2", 0, 1), ("E1", 1, 2), ("E1", 2, 3)])
        self.assertEqual(self.rows("SELECT cam_id FROM cameras ORDER BY 1"), [("gate",), ("lobby",)])

    def test_storing_twice_changes_nothing(self):
        batch = [rec(0, users=["E1"]), rec(1, users=["E1"], unknown=2), rec(40, users=["E1"])]
        self.r.store(batch)
        before = self.stays()
        self.r.store(batch)
        self.assertEqual(self.stays(), before)
        self.assertEqual(self.rows("SELECT count(*), max(faces) FROM unknown_visits"), [(1, 2)])

    def test_unknown_faces_are_one_visit_with_the_highest_count(self):
        self.r.store([rec(0, unknown=1), rec(1, unknown=3), rec(2, unknown=1), rec(50, unknown=1)])
        self.assertEqual(self.rows("SELECT faces, last_seen - first_seen FROM unknown_visits ORDER BY first_seen"),
                         [(3, timedelta(seconds=3)), (1, timedelta(seconds=1))])

    def test_bad_records_are_skipped_and_the_newest_second_is_returned(self):
        newest = self.r.store([{"CamID": "gate"}, rec(0, users=["E1"]), rec(7), {"Time_stamp": "nonsense"}])
        self.assertEqual(newest, T0 + 7)
        self.assertEqual(self.stays(), [("E1", 0, 1)])
        self.assertIsNone(self.r.store([]))

    def test_resume_from_is_the_second_after_the_newest_stay(self):
        self.assertEqual(self.r.resume_from(), 0)
        self.r.store([rec(0, users=["E1"]), rec(4, unknown=1)])
        self.assertEqual(self.r.resume_from(), T0 + 5)

    def test_a_restarted_recorder_extends_the_open_stay(self):
        self.r.store([rec(0, users=["E1"])])
        recorder.Recorder(self.conn, gap_s=10).store([rec(1, users=["E1"])])
        self.assertEqual(self.stays(), [("E1", 0, 2)])

    def test_a_recording_is_kept_apart_from_live_and_can_be_stored_again(self):
        self.r.store([rec(0, users=["E1"])])
        self.conn.execute("INSERT INTO recordings (camera_id, file, start_time) "
                          "SELECT id, 'gate.mkv', now() FROM cameras")
        rid = self.rows("SELECT id FROM recordings")[0][0]
        self.r.store([rec(1, users=["E1"], unknown=1), rec(2, users=["E1"])], recording=rid)
        self.assertEqual(self.stays(), [("E1", 0, 1), ("E1", 1, 3)])
        self.assertEqual(self.r.resume_from(), T0 + 1)          # the recording does not move the live position
        self.conn.execute("DELETE FROM sightings WHERE recording_id = %s", (rid,))
        self.r.store([rec(1, users=["E1"])], recording=rid)
        self.assertEqual(self.stays(), [("E1", 0, 1), ("E1", 1, 2)])
        self.conn.execute("DELETE FROM recordings")
        self.assertEqual(self.stays(), [("E1", 0, 1)])
        self.assertEqual(self.rows("SELECT count(*) FROM unknown_visits"), [(0,)])

    def test_one_batch_or_second_by_second_gives_the_same_rows(self):
        batch = ([rec(s, users=["E1", "E2"], unknown=s % 3) for s in range(6)] + [rec(6), rec(17, users=["E1"]),
                 rec(18, cam="lobby", zone="2", users=["E1"], unknown=4), rec(40, users=["E2"], unknown=1)])
        seen = ("SELECT 's', p.employee_id, c.cam_id, s.region, s.first_seen, s.last_seen, 0 FROM sightings s "
                "JOIN people p ON p.id = s.person_id JOIN cameras c ON c.id = s.camera_id UNION ALL "
                "SELECT 'u', '', c.cam_id, u.region, u.first_seen, u.last_seen, u.faces FROM unknown_visits u "
                "JOIN cameras c ON c.id = u.camera_id ORDER BY 1, 2, 3, 4, 5")
        self.r.store(batch)
        together = self.rows(seen)
        self.conn.execute("TRUNCATE sightings, unknown_visits")
        for r in batch:
            self.r.store([r])
        self.assertEqual(self.rows(seen), together)
        self.assertEqual(len([r for r in together if r[0] == "s"]), 5)

    def test_run_records_until_it_is_told_to_stop(self):
        asked, stop = [], threading.Event()

        def read(since):
            asked.append(since)
            if len(asked) == 1:
                return [rec(0, users=["E1"]), rec(1, users=["E1"])]
            if len(asked) == 2:
                raise OSError("the bridge is away")         # said, and tried again: the next read carries on
            stop.set()
            return [rec(2, users=["E1"])]

        self.conn.commit()
        said = []
        stop.wait = lambda seconds: None                    # no waiting between the reads
        t = threading.Thread(target=recorder.run, args=(
            psycopg.conninfo.make_conninfo(DB, options=f"-c search_path={self.schema}"), read,
            lambda: [{"id": "gate", "state": "online"}], 10, 0.01, stop, said.append))
        t.start()
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertEqual(asked, [0, T0 + 2, T0 + 2])
        self.assertIn("the bridge is away", said[1])
        self.assertEqual(self.stays(), [("E1", 0, 3)])
        self.assertEqual(self.rows("SELECT state FROM camera_events"), [("online",)])

    # ------------------------------------------------------------------------------------------ camera states
    def test_camera_events_only_on_a_change(self):
        cams = [{"cam": 0, "id": "gate", "state": "online", "detail": ""},
                {"cam": 1, "id": None, "state": "offline", "detail": "no answer"}, "nonsense"]
        self.assertEqual(self.r.store_cameras(cams), 2)
        self.assertEqual(self.r.store_cameras(cams), 0)
        self.assertEqual(recorder.Recorder(self.conn).store_cameras(cams), 0)      # a restart reads the last state
        cams[0]["state"] = "offline"
        self.assertEqual(self.r.store_cameras(cams), 1)
        self.assertEqual(self.r.store_cameras(None), 0)
        self.assertEqual(self.rows("SELECT c.cam_id, e.state, e.detail FROM camera_events e JOIN cameras c "
                                   "ON c.id = e.camera_id ORDER BY e.id"),
                         [("gate", "online", None), ("1", "offline", "no answer"), ("gate", "offline", None)])

    # ---------------------------------------------------------------------------------- migrations, audit, roles
    def test_migrations_run_once(self):
        self.assertEqual(migrate.apply(self.conn), [])

    def test_audit_log(self):
        self.conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('asha', 'HASH', 'admin')")
        uid = self.rows("SELECT id FROM users")[0][0]
        self.conn.commit()
        self.conn.execute("SELECT set_config('app.user_id', %s, true)", (str(uid),))    # as SET LOCAL does
        self.conn.execute("INSERT INTO people (employee_id, name) VALUES ('E1', 'One')")
        self.conn.execute("UPDATE people SET department = 'Weaving'")
        self.conn.execute("INSERT INTO cameras (cam_id, url) VALUES ('gate', 'rtsp://u:SECRET@10.0.0.5/s')")
        self.conn.commit()
        self.r.store([rec(0, unknown=1), rec(1, unknown=1)])        # the recorder's own updates are not audited
        self.conn.execute("UPDATE unknown_visits SET acknowledged_at = now(), acknowledged_by = %s", (uid,))
        self.conn.execute("DELETE FROM people")
        log = self.rows("SELECT action, user_id, detail FROM audit_log ORDER BY id")
        self.assertEqual([(a, u) for a, u, _ in log],
                         [("users.INSERT", None), ("people.INSERT", uid), ("people.UPDATE", uid),
                          ("cameras.INSERT", uid), ("unknown_visits.UPDATE", None), ("people.DELETE", None)])
        self.assertEqual(log[2][2]["department"], "Weaving")
        self.assertNotIn("SECRET", str(log))
        self.assertNotIn("HASH", str(log))

    def test_the_recorder_role_is_enough_and_no_more(self):
        self.conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('asha', 'HASH', 'admin')")
        self.conn.commit()
        self.conn.execute("SET ROLE fp_recorder")
        self.r.store([rec(0, users=["E1"], unknown=1), rec(1, users=["E1"], unknown=1)])
        self.r.store_cameras([{"id": "gate", "state": "online"}])
        self.r.resume_from()
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.stays(), [("E1", 0, 2)])
        self.assertEqual(self.rows("SELECT action FROM audit_log WHERE action LIKE 'people.%'"), [("people.INSERT",)])
        self.conn.commit()
        self.refused("fp_recorder", ["SELECT * FROM users", "SELECT * FROM face_templates", "DELETE FROM sightings",
                                     "UPDATE people SET name = 'x'", "SELECT * FROM audit_log",
                                     "INSERT INTO audit_log (action) VALUES ('x')"])

    def test_the_app_role_cannot_change_the_audit_log(self):
        self.conn.execute("SET ROLE fp_app")
        self.conn.execute("INSERT INTO people (employee_id, name) VALUES ('E1', 'One')")
        self.assertEqual(self.rows("SELECT action FROM audit_log"), [("people.INSERT",)])
        self.assertEqual(self.rows("SELECT * FROM zone_time_daily"), [])
        self.conn.commit()
        self.refused("fp_app", ["DELETE FROM audit_log", "UPDATE audit_log SET action = 'x'",
                                "INSERT INTO audit_log (action) VALUES ('x')", "UPDATE sightings SET region = 1"])

    # --------------------------------------------------------------------------------------------------- views
    def test_zone_time_joins_overlaps_and_splits_at_midnight(self):
        day = 86400 - T0 % 86400            # seconds from T0 to the next midnight (UTC)
        # two cameras of one zone see E1 at once: 0-10 and 5-20 are 20 seconds, not 25
        self.r.store([rec(s, cam="a", users=["E1"]) for s in range(10)])
        self.r.store([rec(s, cam="b", users=["E1"]) for s in range(5, 20)])
        # and a stay from 30 s before midnight to 60 s after it
        self.r.store([rec(s, cam="a", users=["E1"]) for s in range(day - 30, day + 60)])
        self.conn.execute("INSERT INTO zones (name) VALUES ('Hall')")
        self.conn.execute("UPDATE cameras SET role = 'zone', zone_id = (SELECT id FROM zones)")
        self.assertEqual(self.rows("SELECT time_present FROM zone_time_daily ORDER BY day"),
                         [(timedelta(seconds=50),), (timedelta(seconds=60),)])
        self.assertEqual(self.rows("SELECT count(*) FROM zone_stays"), [(2,)])

    def test_views(self):
        self.r.store([rec(0, users=["E1"]), rec(100, cam="hall", users=["E1"]), rec(101, cam="hall", users=["E1"]),
                      rec(200, cam="out", users=["E1"])])
        self.conn.execute("INSERT INTO zones (name) VALUES ('Hall')")
        self.conn.execute("UPDATE cameras SET role = 'entry' WHERE cam_id = 'gate'")
        self.conn.execute("UPDATE cameras SET role = 'exit' WHERE cam_id = 'out'")
        self.conn.execute("UPDATE cameras SET role = 'zone', zone_id = (SELECT id FROM zones) WHERE cam_id = 'hall'")
        self.assertEqual(self.rows("SELECT employee_id, first_entry, last_exit, time_on_premises "
                                   "FROM attendance_daily"), [("E1", at(0), at(201), timedelta(seconds=201))])
        self.assertEqual(self.rows("SELECT zone, time_present FROM zone_time_daily WHERE zone IS NOT NULL"),
                         [("Hall", timedelta(seconds=2))])
        self.assertEqual(self.rows("SELECT employee_id, cam_id, last_seen FROM person_last_seen"),
                         [("E1", "out", at(201))])


if __name__ == "__main__":
    unittest.main()
