"""The database side of Faces: one thread that connects, reads the stored faces once and writes every change."""
import time

import psycopg
from psycopg import sql

EMB_BYTES = 1024            # one gallery row: 512 half floats


class DatabasePart:
    """The part of Faces that talks to PostgreSQL."""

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
