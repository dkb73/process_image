#!/usr/bin/env python3
"""Writes who was where into PostgreSQL, one row per stay (needs psycopg 3: see requirements.txt).

It reads the bridge's `GET /presence` every few seconds and turns the per-second records into stays:

    sightings       a named person in one region of one camera, first_seen up to last_seen
    unknown_visits  faces that were not recognised, per camera and region

A second that follows a stay of the same person, camera and region within REC_GAP_S seconds extends that stay; a
longer absence starts a new row. So a name that drops out for a few seconds does not split a visit.

A name in `Users` is matched to people.employee_id, and a CamID to cameras.cam_id. One that is not there yet gets a
row of its own, so nothing is dropped; give the person a name and the camera a zone and a role afterwards.

It also reads `GET /readyz` and writes a row into camera_events each time an IP camera changes state.

After a restart it carries on from the newest row in the database. The bridge keeps 600 seconds, so a recorder that
was down for less than that loses nothing.

The tables are made by migrate.py, which must have been run. The recorder needs no more than the role fp_recorder.

ponytail: reads /presence, not the result lines, so it has no track IDs and no pictures (the `snapshot` columns stay
empty), and a person the pipeline fails to recognise counts as an unknown face. Read the bridge's WebSocket as a
viewer when the dashboard needs snapshots.

Environment:
  REC_DB      PostgreSQL address (default postgresql://postgres:postgres@127.0.0.1:5432/fastpipe). On site: a
              login that is a member of fp_recorder
  REC_BRIDGE  the bridge (default http://127.0.0.1:8765)
  REC_GAP_S   longest absence that still counts as the same stay (default 60)
  REC_POLL_S  seconds between two reads (default 2)

run: python3 recorder.py
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import psycopg

ONE_S = timedelta(seconds=1)

_EXTEND = """
UPDATE {table} SET first_seen = LEAST(first_seen, %(t)s), last_seen = GREATEST(last_seen, %(end)s){more}
WHERE id = (SELECT id FROM {table}
            WHERE {key} AND camera_id = %(cam)s AND region = %(region)s
              AND recording_id IS NOT DISTINCT FROM %(recording)s
              AND first_seen <= %(end)s + %(gap)s AND last_seen >= %(t)s - %(gap)s
            ORDER BY last_seen DESC LIMIT 1)
"""
# Seconds must come in time order within the live cameras and within one recording: a second that closes the gap
# between two existing stays would extend one and leave two rows. /presence and a recording both deliver in order.
_EXTEND_SIGHTING = _EXTEND.format(table="sightings", key="person_id = %(person)s", more="")
_EXTEND_UNKNOWN = _EXTEND.format(table="unknown_visits", key="true", more=", faces = GREATEST(faces, %(faces)s)")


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

    def store(self, records, recording=None):
        """Write the records of GET /presence, in one transaction. Returns the newest second in them as unix
        seconds, or None when there was nothing usable. Storing the same records twice changes nothing.

        `recording` is a recordings.id when the records come from an uploaded recording (their Time_stamp must
        already be the recording's start time plus the offset), and None for the live cameras."""
        newest = None
        try:
            with self.conn.cursor() as cur:
                for r in records:
                    try:
                        t = datetime.strptime(r["Time_stamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                        cam_id, region = str(r["CamID"]), int(r["ZoneID"])
                        users, unknown = list(r["Users"]), int(r["Unknown"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if newest is None or t > newest:
                        newest = t
                    if not users and unknown <= 0:
                        continue
                    row = {"t": t, "end": t + ONE_S, "gap": self.gap, "region": region, "recording": recording,
                           "cam": self._id(cur, "cameras", "cam_id", cam_id)}
                    for name in users:
                        row["person"] = self._id(cur, "people", "employee_id", str(name), "name")
                        cur.execute(_EXTEND_SIGHTING, row)
                        if cur.rowcount == 0:
                            cur.execute("INSERT INTO sightings (person_id, camera_id, region, first_seen, last_seen, "
                                        "recording_id) VALUES (%(person)s, %(cam)s, %(region)s, %(t)s, %(end)s, "
                                        "%(recording)s)", row)
                    if unknown > 0:
                        row["faces"] = unknown
                        cur.execute(_EXTEND_UNKNOWN, row)
                        if cur.rowcount == 0:
                            cur.execute("INSERT INTO unknown_visits (camera_id, region, first_seen, last_seen, faces, "
                                        "recording_id) VALUES (%(cam)s, %(region)s, %(t)s, %(end)s, %(faces)s, "
                                        "%(recording)s)", row)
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


def main():
    db = os.environ.get("REC_DB", "postgresql://postgres:postgres@127.0.0.1:5432/fastpipe")
    bridge = os.environ.get("REC_BRIDGE", "http://127.0.0.1:8765").rstrip("/")
    gap_s = float(os.environ.get("REC_GAP_S", "60"))
    poll_s = float(os.environ.get("REC_POLL_S", "2"))
    while True:
        try:
            with psycopg.connect(db) as conn:
                rec = Recorder(conn, gap_s)
                since = rec.resume_from()
                print(f"[recorder] connected; reading {bridge}/presence from second {since}", flush=True)
                while True:
                    with urllib.request.urlopen(f"{bridge}/presence?since={since}", timeout=10) as resp:
                        newest = rec.store(json.load(resp))
                    if newest is not None:
                        since = newest + 1
                    rec.store_cameras(_get_json(f"{bridge}/readyz")["checks"]["session"].get("cameras"))
                    time.sleep(poll_s)
        except KeyboardInterrupt:
            return 0
        except Exception as e:      # the bridge or the database is away: say so and try again
            print(f"[recorder] {type(e).__name__}: {e}; trying again in 5 s", file=sys.stderr, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
