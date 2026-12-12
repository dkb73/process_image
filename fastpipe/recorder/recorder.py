#!/usr/bin/env python3
"""Writes who was where into PostgreSQL, one row per stay (needs psycopg 3: see requirements.txt).

It reads the bridge's `GET /presence` every few seconds and turns the per-second records into stays:

    sightings       a named person in one region of one camera, first_seen up to last_seen
    unknown_visits  faces that were not recognised, per camera and region

A second that follows a stay of the same person, camera and region within REC_GAP_S seconds extends that stay; a
longer absence starts a new row. So a name that drops out for a few seconds does not split a visit.

One read is one batch and one transaction. The seconds of a batch are joined first (fold), so a person who stood at
a camera for the whole batch costs one statement, not one a second, and the statements of a batch go to the database
together. The newest stay in the database is therefore up to REC_POLL_S seconds old, plus the two seconds the bridge
waits before it finishes a second.

A name in `Users` is matched to people.employee_id, and a CamID to cameras.cam_id. One that is not there yet gets a
row of its own, so nothing is dropped; give the person a name and the camera a zone and a role afterwards.

It also reads `GET /readyz` and writes a row into camera_events each time an IP camera changes state.

After a restart it carries on from the newest row in the database. The bridge keeps 600 seconds, so a recorder that
was down for less than that loses nothing.

The tables are made by migrate.py, which must have been run. The recorder needs no more than the role fp_recorder.

Two ways to run it. As this program, beside the bridge (below). Or inside the bridge: set FP_RECORD_DB in the
bridge's environment and it runs the recorder itself for as long as it runs, with no program to start and no
request over HTTP (fastpipe/service/bridge_parts/sessions/recording.py). Use one of the two, not both.

ponytail: reads /presence, not the result lines, so it has no track IDs and no pictures (the `snapshot` columns stay
empty), and a person the pipeline fails to recognise counts as an unknown face. Read the bridge's WebSocket as a
viewer when the dashboard needs snapshots.

Environment:
  REC_DB      PostgreSQL address (default postgresql://postgres:postgres@127.0.0.1:5432/fastpipe). On site: a
              login that is a member of fp_recorder
  REC_BRIDGE  the bridge (default http://127.0.0.1:8765)
  REC_GAP_S   longest absence that still counts as the same stay (default 60)
  REC_POLL_S  seconds between two reads, which is the size of one batch (default 5)

run: python3 recorder.py
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import psycopg

ONE_S = timedelta(seconds=1)

# Extend the stay this piece belongs to, or start one. A piece belongs to a stay of the same person (or, for unknown
# faces, of anybody), camera, region and recording that it touches or misses by no more than the gap.
_STORE = """
WITH hit AS (
    UPDATE {table} SET first_seen = LEAST(first_seen, %(t)s), last_seen = GREATEST(last_seen, %(end)s){more}
    WHERE id = (SELECT id FROM {table}
                WHERE {key} AND camera_id = %(cam)s AND region = %(region)s
                  AND recording_id IS NOT DISTINCT FROM %(recording)s::bigint
                  AND first_seen <= %(end)s + %(gap)s AND last_seen >= %(t)s - %(gap)s
                ORDER BY last_seen DESC LIMIT 1)
    RETURNING id)
INSERT INTO {table} ({col}, camera_id, region, first_seen, last_seen, recording_id)
SELECT %({col})s, %(cam)s, %(region)s, %(t)s, %(end)s, %(recording)s::bigint WHERE NOT EXISTS (SELECT 1 FROM hit)
"""
# Pieces must come in time order within the live cameras and within one recording: a piece that closes the gap
# between two existing stays would extend one and leave two rows. /presence and a recording both deliver in order.
_STORE_SIGHTING = _STORE.format(table="sightings", key="person_id = %(person_id)s", more="", col="person_id")
_STORE_UNKNOWN = _STORE.format(table="unknown_visits", key="true", more=", faces = GREATEST(faces, %(faces)s)",
                               col="faces")


def _runs(seconds, gap):
    """(first, last) of each run in `seconds` (sorted): a second joins the run before it when no more than `gap`
    lies between the end of that run and its own start. That is the rule _STORE applies to rows."""
    first = last = seconds[0]
    for t in seconds[1:]:
        if t - (last + ONE_S) > gap:
            yield first, last
            first = t
        last = t
    yield first, last


def fold(records, gap):
    """One batch of GET /presence records as pieces of stays, so that a batch costs one statement per person and
    place instead of one per person and second. Records that cannot be read are skipped. Returns
        known    [(name, CamID, region, first second, last second)]
        unknown  [(CamID, region, first second, last second, the most faces in one of those seconds)]
        newest   the newest second among the records that could be read, or None"""
    seconds_of, faces_of, newest = {}, {}, None      # by (name, CamID, region), and by (CamID, region)
    for record in records:
        try:
            second = datetime.strptime(record["Time_stamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            cam_id, region = str(record["CamID"]), int(record["ZoneID"])
            names, face_count = list(record["Users"]), int(record["Unknown"])
        except (KeyError, TypeError, ValueError):
            continue
        if newest is None or second > newest:
            newest = second
        for name in names:
            seconds_of.setdefault((str(name), cam_id, region), set()).add(second)
        if face_count > 0:
            counts = faces_of.setdefault((cam_id, region), {})
            counts[second] = max(counts.get(second, 0), face_count)
    known, unknown = [], []
    for who_where, seconds in seconds_of.items():
        for first, last in _runs(sorted(seconds), gap):
            known.append((*who_where, first, last))
    for where, counts in faces_of.items():
        for first, last in _runs(sorted(counts), gap):
            most = max(count for second, count in counts.items() if first <= second <= last)
            unknown.append((*where, first, last, most))
    return known, unknown, newest


class Recorder:
    def __init__(self, conn, gap_s=60.0):
        self.conn = conn
        self.gap = timedelta(seconds=gap_s)
        self._ids = {}      # ("people" or "cameras", key) -> row id
        self._states = {}   # camera row id -> the state written last

    def _id(self, cur, table, column, key, extra_col=None):
        """The id of the row whose `column` is `key`, made if it is not there."""
        k = (table, key)
        if k not in self._ids:
            cols, vals = (f"{column}, {extra_col}", "%s, %s") if extra_col else (column, "%s")
            cur.execute(f"INSERT INTO {table} ({cols}) VALUES ({vals}) ON CONFLICT ({column}) DO NOTHING",
                        (key, key) if extra_col else (key,))
            cur.execute(f"SELECT id FROM {table} WHERE {column} = %s", (key,))
            self._ids[k] = cur.fetchone()[0]
        return self._ids[k]

    def _row(self, cur, cam_id, region, first, last, recording, **who):
        """What _STORE takes for one run of seconds. `who` is person_id for a sighting, faces for unknown faces."""
        return dict(who, cam=self._id(cur, "cameras", "cam_id", cam_id), region=region, t=first, end=last + ONE_S,
                    gap=self.gap, recording=recording)

    def store(self, records, recording=None):
        """Write the records of GET /presence, in one transaction. Returns the newest second in them as unix
        seconds, or None when there was nothing usable. Storing the same records twice changes nothing.

        `recording` is a recordings.id when the records come from an uploaded recording (their Time_stamp must
        already be the recording's start time plus the offset), and None for the live cameras."""
        known, unknown, newest = fold(records, self.gap)
        try:
            with self.conn.cursor() as cur:
                sightings = [self._row(cur, cam_id, region, first, last, recording,
                                       person_id=self._id(cur, "people", "employee_id", name, "name"))
                             for name, cam_id, region, first, last in known]
                visits = [self._row(cur, cam_id, region, first, last, recording, faces=most)
                          for cam_id, region, first, last, most in unknown]
                if sightings:
                    cur.executemany(_STORE_SIGHTING, sightings)     # psycopg sends them together (pipeline mode)
                if visits:
                    cur.executemany(_STORE_UNKNOWN, visits)
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            self._ids.clear()       # an id made in the lost transaction may not exist
            raise
        return None if newest is None else int(newest.timestamp())

    def store_cameras(self, cameras):
        """Write a camera_events row for each camera whose state is not the one written last. `cameras` is the
        list under checks.session.cameras of GET /readyz. Returns how many rows were written."""
        wrote = 0
        try:
            with self.conn.cursor() as cur:
                for i, c in enumerate(cameras if isinstance(cameras, list) else ()):
                    if not isinstance(c, dict) or not isinstance(c.get("state"), str):
                        continue
                    cam = self._id(cur, "cameras", "cam_id", str(c.get("id") or c.get("cam", i)))
                    if cam not in self._states:
                        cur.execute("SELECT state FROM camera_events WHERE camera_id = %s ORDER BY at DESC, id DESC "
                                    "LIMIT 1", (cam,))
                        last = cur.fetchone()
                        self._states[cam] = last and last[0]
                    if self._states[cam] != c["state"]:
                        cur.execute("INSERT INTO camera_events (camera_id, state, detail) VALUES (%s, %s, %s)",
                                    (cam, c["state"], str(c.get("detail") or "")[:500] or None))
                        self._states[cam] = c["state"]
                        wrote += 1
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            self._ids.clear()
            self._states.clear()
            raise
        return wrote

    def resume_from(self):
        """The unix second to ask the bridge for first: the one after the newest stored."""
        row = self.conn.execute(
            "SELECT extract(epoch FROM GREATEST("
            "(SELECT max(last_seen) FROM sightings WHERE recording_id IS NULL), "
            "(SELECT max(last_seen) FROM unknown_visits WHERE recording_id IS NULL)))").fetchone()
        self.conn.commit()
        return int(row[0]) if row[0] is not None else 0


def _get_json(url):
    """The JSON body of `url`, also when the answer is an HTTP error (/readyz answers 503 with the same body)."""
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        with e:
            return json.load(e)


def _say(text):
    print(text, file=sys.stderr, flush=True)


def settings():
    """(gap_s, poll_s) from REC_GAP_S and REC_POLL_S."""
    return float(os.environ.get("REC_GAP_S", "60")), float(os.environ.get("REC_POLL_S", "5"))


def run(db, read, cameras, gap_s, poll_s, stop=None, log=None):
    """Record until `stop` (a threading.Event) is set; without one, for as long as the process runs.

    `read(since)` gives the presence records from unix second `since` on, as GET /presence?since= does, and
    `cameras()` the cameras' states, as under checks.session.cameras of GET /readyz.

    When the database or the bridge is away it says so with `log(text)` (standard error when none is given) and
    tries again 5 seconds later."""
    stop = stop or threading.Event()        # none given: one that is never set
    log = log or _say
    while not stop.is_set():
        try:
            with psycopg.connect(db) as conn:
                rec = Recorder(conn, gap_s)
                since = rec.resume_from()
                log(f"[recorder] connected; recording from second {since}")
                while not stop.is_set():
                    newest = rec.store(read(since))
                    if newest is not None:
                        since = newest + 1
                    rec.store_cameras(cameras())
                    stop.wait(poll_s)
        except Exception as e:      # the bridge or the database is away: say so and try again
            log(f"[recorder] {type(e).__name__}: {str(e).strip()[:200]}; trying again in 5 s")
            stop.wait(5)


def main():
    db = os.environ.get("REC_DB", "postgresql://postgres:postgres@127.0.0.1:5432/fastpipe")
    bridge = os.environ.get("REC_BRIDGE", "http://127.0.0.1:8765").rstrip("/")

    def read(since):
        with urllib.request.urlopen(f"{bridge}/presence?since={since}", timeout=10) as resp:
            return json.load(resp)

    def cameras():
        return _get_json(f"{bridge}/readyz")["checks"]["session"].get("cameras")

    _say(f"[recorder] reading {bridge}/presence")
    try:
        run(db, read, cameras, *settings())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
