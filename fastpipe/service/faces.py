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
import struct
import threading
import time
import zlib

import psycopg
from psycopg import sql

EMB_BYTES = 1024            # one gallery row: 512 half floats
WAITING = 1000              # writes kept while the database is away


def png(rgb, w, h):
    """An RGB picture (3 bytes per pixel, rows from the top) as a PNG file."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    lines = b"".join(b"\x00" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(lines, 9)) + chunk(b"IEND", b""))


class Faces:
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

    # ---- the thread that talks to the database
    def _run(self):
        conn = job = None
        said = None
        while True:
            try:
                if conn is None:
                    conn = psycopg.connect(self.dsn, autocommit=True, connect_timeout=10,
                                           application_name="fastpipe-bridge")
                    self._open(conn)
                    if self.state == "wrong key":
                        conn.close()
                        return
                    said = None
                if job is None:
                    job = self.jobs.get()
                self._write(conn, job)
                job = None
            except Exception as e:      # the database is away, or lacks the tables: say so once, try again
                if isinstance(e, (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable,
                                  psycopg.errors.UndefinedFunction, LookupError)):
                    self.state, self.detail = "old tables", "run fastpipe/recorder/migrate.py on this database"
                elif job is not None and conn is not None and not isinstance(
                        e, (psycopg.OperationalError, psycopg.InterfaceError)):
                    # the database answered and refused this one write: waiting will not change that
                    if job[0] == "person":      # no name and no ID in the log
                        self.log(f"[faces] a person's name was not written: {type(e).__name__} "
                                 "(fastpipe/recorder/migrate.py brings the database up to date)")
                    else:
                        self.log(f"[faces] the face for label {job[1]} was not written: {type(e).__name__}: "
                                 f"{str(e).strip()[:200]}")
                    job = None
                    self.dropped += 1
                    continue
                else:
                    self.state, self.detail = "connecting", f"{type(e).__name__}: {str(e).strip()[:200]}"
                if said != self.detail:
                    said = self.detail
                    self.log(f"[faces] {self.detail}; trying again every {self.retry_s:g} s")
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(self.retry_s)

    def _open(self, conn):
        """A new connection: find pgcrypto, and the first time read the stored faces."""
        row = conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
                           "WHERE e.extname = 'pgcrypto'").fetchone()
        if not row:
            raise LookupError("no pgcrypto")
        self._crypt = sql.Identifier(row[0])
        if not self.loaded:
            stored = conn.execute(
                "SELECT t.id, t.label, p.employee_id FROM face_templates t JOIN people p ON p.id = t.person_id "
                "WHERE t.model = %s AND t.label IS NOT NULL AND p.active ORDER BY t.label", (self.model,)).fetchall()
            opened, failed = {}, 0
            q = sql.SQL("SELECT {}.pgp_sym_decrypt_bytea(template, %s::text) FROM face_templates WHERE id = %s") \
                .format(self._crypt)
            for tid, label, name in stored:
                try:
                    data = conn.execute(q, (self.key, tid)).fetchone()[0]
                except psycopg.errors.ExternalRoutineInvocationException:
                    data = None                 # pgcrypto: wrong key or corrupt data
                if data is not None and len(data) == EMB_BYTES:
                    opened[label] = (name, bytes(data))
                else:
                    failed += 1
            if stored and not opened:
                self.state = "wrong key"
                self.detail = (f"FP_FACE_KEY does not open the {len(stored)} faces stored for {self.model}: "
                               "none is loaded and none will be stored")
                self.log("[faces] " + self.detail)
                return
            if failed:
                self.log(f"[faces] {failed} stored faces could not be opened and are left out")
            with self.lock:
                for label, v in opened.items():
                    self._rows.setdefault(label, v)     # a face stored meanwhile is newer
            self.loaded = True
            self.log(f"[faces] {len(opened)} faces of {self.model} loaded from the database")
        self.state, self.detail = "ready", ""
        if self.on_loaded:
            cb, self.on_loaded = self.on_loaded, None
            cb()

    def _write(self, conn, job):
        if job[0] == "forget":
            conn.execute("DELETE FROM face_templates WHERE model = %s AND label = %s", (self.model, job[1]))
            return
        if job[0] == "person":
            conn.execute("INSERT INTO people (employee_id, name) VALUES (%s, %s) "
                         "ON CONFLICT (employee_id) DO UPDATE SET name = EXCLUDED.name", job[1:])
            return
        _, label, name, row, picture, w, h = job
        enc = sql.SQL("{}.pgp_sym_encrypt_bytea(%s::bytea, %s::text, 'cipher-algo=aes256, compress-algo=0')") \
            .format(self._crypt)
        with conn.transaction():
            conn.execute("INSERT INTO people (employee_id, name) VALUES (%s, %s) ON CONFLICT (employee_id) DO NOTHING",
                         (name, name))
            person = conn.execute("SELECT id FROM people WHERE employee_id = %s", (name,)).fetchone()[0]
            conn.execute("DELETE FROM face_templates WHERE model = %s AND label = %s", (self.model, label))
            if picture:
                conn.execute(sql.SQL("INSERT INTO face_templates (person_id, model, label, template, image, image_w, "
                                     "image_h) VALUES (%s, %s, %s, {e}, {e}, %s, %s)").format(e=enc),
                             (person, self.model, label, row, self.key, picture, self.key, w, h))
            else:
                conn.execute(sql.SQL("INSERT INTO face_templates (person_id, model, label, template) "
                                     "VALUES (%s, %s, %s, {e})").format(e=enc),
                             (person, self.model, label, row, self.key))
