#!/usr/bin/env python3
"""The faces the pipeline knows, kept in PostgreSQL so that they outlast it (needs psycopg 3).

bridge.py imports this only when FP_DB is set; without it the bridge stays standard library only and a face lasts
until fastpipe stops, as before.

fastpipe keeps its faces in GPU memory: one row of 512 numbers per person (the gallery), lost when it exits. With
this, the bridge writes each face fastpipe stores to the database, and gives every stored face back to fastpipe each
time it starts:

    enrol      fastpipe's "enrolled" event carries the row and the picture it was made from
               -> save()   people + face_templates (migrations 001 and 002 of fastpipe/recorder)
    start      rows()      -> the bridge sends one control line "G <label> <row>" per face, and the names
    forget     forget()    the row is deleted; the bridge sends "G <label> -"

One row of face_templates per gallery row (label) and recogniser (model): storing a face under a label that is in
use replaces it. Rows of another recogniser are left alone and not loaded, because embeddings of different models do
not compare. The faces of people with people.active = false are not loaded. The name given with enroll is the
person's people.employee_id, the same key the recorder uses.

template and image are encrypted in the database with pgcrypto under the key FP_FACE_KEY. Without a key nothing is
stored or loaded. A key that does not open the stored faces turns the store off until the bridge is started with the
right one, so that faces under two keys never mix.

Writes are made by one thread, in order. While the database is away they wait (the newest 1000) and the bridge goes
on from its own copy, so a pipeline restart still gets every face.
"""
import queue
import threading

from faces_parts.database import EMB_BYTES, DatabasePart
from faces_parts.picture import png

WAITING = 1000              # writes kept while the database is away


class Faces(DatabasePart):
    """state: "connecting"  no answer from the database yet, or it went away
              "ready"       the stored faces are loaded and new ones are written
              "no key"      FP_FACE_KEY is not set: nothing is stored or loaded
              "wrong key"   the key does not open the stored faces: nothing is stored or loaded
              "old tables"  the database lacks migration 002: run fastpipe/recorder/migrate.py"""

    def __init__(self, dsn, key, model, log, on_loaded=None, retry_s=5.0):
        self.dsn, self.key, self.model, self.log = dsn, key, model, log
        self.on_loaded = on_loaded      # called once, when the stored faces have been read
        self.retry_s = retry_s
        self.lock = threading.Lock()
        self._rows = {}                 # label -> (name, the gallery row): what fastpipe is given when it starts
        self.jobs = queue.Queue()
        self.state = "connecting" if key else "no key"
        self.detail = "" if key else "FP_FACE_KEY is not set: faces are not kept"
        self.loaded = False
        self.dropped = 0
        self._crypt = None
        if key:
            threading.Thread(target=self._run, daemon=True).start()
        else:
            log("[faces] " + self.detail)

    # ---- what the bridge calls (never blocks on the database)
    def rows(self):
        """[(label, name, row)] of every face to give fastpipe, by label."""
        with self.lock:
            return [(label, name, row) for label, (name, row) in sorted(self._rows.items())]

    def save(self, label, name, row, rgb=None, w=0, h=0):
        """Keep the face fastpipe stored as gallery row `label` for the person `name`. False when it is not kept."""
        if self.state in ("no key", "wrong key") or len(row) != EMB_BYTES or not name:
            return False
        if rgb is not None and len(rgb) != w * h * 3:
            rgb = None
        with self.lock:
            self._rows[label] = (name, row)
        self._put(("save", label, name, row, png(rgb, w, h) if rgb else None, w, h))
        return True

    def person(self, employee_id, name):
        """The person with this employee ID is called `name` (POST /people). Needs migration 004."""
        if self.state not in ("no key", "wrong key"):
            self._put(("person", employee_id, name))

    def forget(self, label):
        """The face in gallery row `label` is not to be given to fastpipe again."""
        with self.lock:
            had = self._rows.pop(label, None) is not None
        if self.state not in ("no key", "wrong key"):
            self._put(("forget", label))
        return had

    def status(self):
        with self.lock:
            n = len(self._rows)
        return {"state": self.state, "stored": n, "waiting": self.jobs.qsize(), "dropped": self.dropped,
                "detail": self.detail}

    def _put(self, job):
        if self.jobs.qsize() >= WAITING:
            self.dropped += 1
            if self.dropped == 1:
                self.log(f"[faces] the database has been away for {WAITING} changes: further ones are not kept")
            return
        self.jobs.put(job)
