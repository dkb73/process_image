#!/usr/bin/env python3
"""Tests for the faces bridge.py keeps (fastpipe/service/faces.py and the bridge's side of it), with fake_fastpipe.py in place of
the pipeline: no GPU, no camera.

NoDatabase runs anywhere (standard library only). The other classes need psycopg 3 and a PostgreSQL they may make
schemas in, and are skipped without them:

    FP_TEST_DB=postgresql://postgres:postgres@127.0.0.1:5432/fastpipe python3 test_faces.py

Each of those tests works in a schema of its own (faces_<number>_<k>) and drops it at the end. The roles of
fastpipe/recorder/migrations belong to the whole server and stay. Connect as a superuser.

Not covered here: the real pipeline (that a row given back with G matches the same face again), a database that
answers only after the pipeline is ready, a database on another machine.
"""
import base64
import http.client
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import unittest
import urllib.parse
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "fastpipe", "recorder"))      # migrate.py
import fake_fastpipe as fake  # noqa: E402
from test_bridge import GATE, LOBBY, Bridge, event, result, until  # noqa: E402
from bridge_parts.sessions.enroll import combine  # noqa: E402

DB = os.environ.get("FP_TEST_DB", "postgresql://postgres:postgres@127.0.0.1:5432/fastpipe")
KEY = "a key for the tests"
MODEL = "rec_edgeface_s_fp16"       # the recogniser the test bridge is given (Bridge writes its engine file)
try:
    import psycopg
    import migrate
    import faces as faces_mod
    with psycopg.connect(DB, connect_timeout=3):
        pass
    NO_DB = None
except Exception as e:      # no driver, or no server: the tests that need them are skipped
    NO_DB = f"no PostgreSQL to test with ({type(e).__name__}: {str(e).strip()[:80]})"


def label_of(m, track):
    """The label a result line gives one track, or None when the track is not in it."""
    for b in m["b"]:
        if b[4] == track:
            return b[6]
    return None


def enroll(v, cam, track, label, name):
    v.raw(json.dumps({"op": "enroll", "cam": cam, "track": track, "label": label, "name": name}))
    return v.wait(event("enrolled", cam=cam, track=track, label=label))


class NoDatabase(unittest.TestCase):
    """Without FP_DB: nothing is kept, the face itself still stays inside the bridge, and forget works."""

    @classmethod
    def setUpClass(cls):
        cls.b = Bridge(cameras=[{"url": GATE, "id": "gate"}])

    @classmethod
    def tearDownClass(cls):
        cls.b.close()

    def tearDown(self):
        self.b.hang_up()

    def test_the_face_is_not_passed_on(self):
        v, w = self.b.viewer(), self.b.viewer()
        v.wait(result(0), 15)
        for who in (v, w):
            if who is w:
                m = w.wait(event("enrolled", label=3))
            else:
                m = enroll(v, 0, 1, 3, "carol")
            self.assertEqual(sorted(m), ["cam", "event", "label", "track"])
        row = base64.b64encode(fake.face_row(0, 1)).decode()
        self.assertNotIn(row[:60], self.b.log())
        self.assertNotIn("faces", self.b.get("/readyz")[1])

    def test_forget(self):
        v, w = self.b.viewer(), self.b.viewer()
        v.wait(result(0), 15)
        enroll(v, 0, 2, 4, "dana")
        w.wait(event("name", label=4, name="dana"))
        v.wait(lambda m: result(0)(m) and label_of(m, 2) == 4)
        at = len(self.b.controls())
        w.raw('{"op":"forget","label":4}')
        for who in (v, w):
            self.assertIsNone(who.wait(event("name", label=4))["name"])
        self.assertEqual(until(lambda: [c for c in self.b.controls(at) if c.startswith("G ")]), ["G 4 -"])
        v.wait(lambda m: result(0)(m) and label_of(m, 2) == -1)
        x = self.b.viewer()
        self.assertNotIn("4", x.wait(event("session"))["names"])
        # a label nobody was stored under: the same answer, and nothing breaks
        w.raw('{"op":"forget","label":299}')
        self.assertIsNone(w.wait(event("name", label=299))["name"])

    def test_forget_refused(self):
        v = self.b.viewer()
        for bad in ('{"op":"forget"}', '{"op":"forget","label":300}', '{"op":"forget","label":-1}',
                    '{"op":"forget","label":"4"}', '{"op":"forget","label":1.5}', '{"op":"forget","label":true}'):
            at = v.mark()
            v.raw(bad)
            self.assertIn("label", v.wait(event("error"))["message"], bad)
            self.assertEqual(v.got(event("name"), at), [])


@unittest.skipIf(NO_DB, NO_DB)
class WithDatabase(unittest.TestCase):
    schemas = 0

    def setUp(self):
        WithDatabase.schemas += 1
        self.schema = f"faces_{os.getpid()}_{WithDatabase.schemas}"
        self.conn = psycopg.connect(DB, autocommit=True)
        self.conn.execute(f"CREATE SCHEMA {self.schema}")
        self.conn.execute(f"SET search_path TO {self.schema}")
        self.assertEqual(migrate.apply(self.conn), ["001_init.sql", "002_faces.sql", "003_person_search.sql", "004_person_name.sql"])
        self.crypt = self.conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n "
                                       "ON n.oid = e.extnamespace WHERE e.extname = 'pgcrypto'").fetchone()[0]
        # the bridge's own connections work in the same schema
        sep = "&" if "?" in DB else "?"
        self.dsn = DB + sep + "options=" + urllib.parse.quote(f"-c search_path={self.schema}")
        self.bridges = []

    def tearDown(self):
        for b in self.bridges:
            b.close()
        self.conn.execute("RESET ROLE")
        self.conn.execute(f"DROP SCHEMA {self.schema} CASCADE")
        self.conn.close()

    def bridge(self, key=KEY, cameras=({"url": GATE, "id": "gate"}, {"url": LOBBY, "id": "lobby"}), **env):
        e = {"FP_DB": self.dsn}
        if key:
            e["FP_FACE_KEY"] = key
        e.update(env)
        b = Bridge(cameras=list(cameras), env=e)
        self.bridges.append(b)
        return b

    def close(self, b):
        self.bridges.remove(b)
        return b.close()

    def rows(self, sql, *args):
        return self.conn.execute(sql, args or None).fetchall()

    def stored(self):
        """[(label, employee_id, model)] of every stored face."""
        return self.rows("SELECT t.label, p.employee_id, t.model FROM face_templates t JOIN people p "
                         "ON p.id = t.person_id ORDER BY t.model, t.label")

    def opened(self, column, label, key=KEY):
        return bytes(self.rows(f"SELECT {self.crypt}.pgp_sym_decrypt_bytea({column}, %s) FROM face_templates "
                               "WHERE model = %s AND label = %s", key, MODEL, label)[0][0])

    def faces(self, b):
        return b.get("/readyz")[1]["faces"]


class Kept(WithDatabase):
    def test_kept_encrypted_and_given_back(self):
        a = self.bridge()
        self.assertEqual(until(lambda: self.faces(a)["state"] == "ready" and self.faces(a))["stored"], 0)
        v = a.viewer()
        v.wait(result(1), 15)      # both cameras are online
        self.assertEqual(sorted(enroll(v, 0, 1, 7, "E1001")), ["cam", "event", "label", "track"])
        enroll(v, 1, 2, 8, "E1002")
        until(lambda: len(self.stored()) == 2)
        self.assertEqual(self.stored(), [(7, "E1001", MODEL), (8, "E1002", MODEL)])
        self.assertEqual(self.rows("SELECT employee_id, name, active FROM people ORDER BY 1"),
                         [("E1001", "E1001", True), ("E1002", "E1002", True)])
        # what is in the table is not the face
        row, picture = fake.face_row(0, 1), fake.face_picture(0, 1)
        raw_t, raw_i, w, h = self.rows("SELECT template, image, image_w, image_h FROM face_templates WHERE label = 7")[0]
        self.assertNotIn(row[:16], bytes(raw_t))
        self.assertNotIn(b"PNG", bytes(raw_i))
        self.assertEqual((w, h), (112, 112))
        # and the key opens it: the row as fastpipe gave it, the picture as a PNG of the same pixels
        self.assertEqual(self.opened("template", 7), row)
        png = self.opened("image", 7)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", png[16:24]), (112, 112))
        at, data = 8, b""
        while at < len(png):
            n, tag = struct.unpack(">I4s", png[at:at + 8])
            if tag == b"IDAT":
                data += png[at + 8:at + 8 + n]
            at += 12 + n
        lines = zlib.decompress(data)
        self.assertEqual(b"".join(lines[y * 337 + 1:(y + 1) * 337] for y in range(112)), picture)
        with self.assertRaises(psycopg.Error):
            self.opened("template", 7, key="another key")
        log = self.close(a)
        self.assertNotIn(KEY, log)
        self.assertNotIn(base64.b64encode(row).decode()[:60], log)

        # a new bridge and a new pipeline: both faces are back before anybody enrols
        b = self.bridge()
        v = b.viewer()
        names = {}
        until(lambda: names.update({m["label"]: m["name"] for m in v.got(event("name"))}) or len(names) == 2)
        self.assertEqual(names, {7: "E1001", 8: "E1002"})
        given = [c.split() for c in b.controls() if c.startswith("G ")]
        self.assertEqual([(g[1], base64.b64decode(g[2])) for g in given],
                         [("7", fake.face_row(0, 1)), ("8", fake.face_row(1, 2))])
        self.assertTrue(all(m["ok"] for m in v.got(event("face"))))
        v.wait(lambda m: result(0)(m) and label_of(m, 1) == 7)
        v.wait(lambda m: result(1)(m) and label_of(m, 2) == 8)
        self.assertEqual(label_of(v.wait(result(0)), 2), -1)
        until(lambda: any("E1001" in r["Users"] for r in b.get("/presence?since=0")[1]), 15)
        self.assertEqual(b.viewer().wait(event("session"))["names"], {"7": "E1001", "8": "E1002"})
        f = self.faces(b)
        self.assertEqual((f["state"], f["stored"], f["dropped"]), ("ready", 2, 0))

    def test_pipeline_started_again(self):
        b = self.bridge(cameras=[{"url": GATE, "id": "gate"}])
        v = b.viewer()
        v.wait(result(0), 15)
        enroll(v, 0, 1, 5, "E7")
        v.wait(event("name", label=5, name="E7"))
        at, mark = len(b.controls()), v.mark()
        with open(b.pidfile) as f:
            os.kill(int(f.read()), signal.SIGKILL)
        self.assertEqual(v.wait(event("session"), 15)["names"], {})
        # the bridge's own copy is enough: the database is not asked again
        self.assertEqual(v.wait(event("name", label=5), 30)["name"], "E7")
        given = until(lambda: [c for c in b.controls(at) if c.startswith("G ")])
        self.assertEqual(given, ["G 5 " + base64.b64encode(fake.face_row(0, 1)).decode()])
        v.wait(lambda m: result(0)(m) and label_of(m, 1) == 5, 15)
        self.assertEqual(len(v.got(event("name"), mark)), 1)

    def test_forget_and_replace(self):
        a = self.bridge()
        v = a.viewer()
        v.wait(result(1), 15)      # both cameras are online
        enroll(v, 0, 1, 7, "E1001")
        enroll(v, 0, 2, 8, "E1002")
        until(lambda: len(self.stored()) == 2)
        # the same label for somebody else: one row, the new person's; the first person is still a person
        enroll(v, 1, 1, 7, "E1003")
        until(lambda: self.stored() == [(7, "E1003", MODEL), (8, "E1002", MODEL)])
        self.assertEqual(self.opened("template", 7), fake.face_row(1, 1))
        self.assertEqual(len(self.rows("SELECT 1 FROM people")), 3)
        v.raw('{"op":"forget","label":8}')
        until(lambda: self.stored() == [(7, "E1003", MODEL)])
        self.assertEqual(self.faces(a)["stored"], 1)
        self.close(a)
        b = self.bridge()
        v = b.viewer()
        v.wait(event("name", label=7, name="E1003"))
        v.wait(lambda m: result(1)(m) and label_of(m, 1) == 7)
        self.assertEqual([c.split()[1] for c in b.controls() if c.startswith("G ")], ["7"])

    def test_who_is_not_loaded(self):
        a = self.bridge()
        v = a.viewer()
        v.wait(result(1), 15)      # both cameras are online
        for track, label, name in ((1, 1, "stays"), (2, 2, "left the company")):
            enroll(v, 0, track, label, name)
        until(lambda: len(self.stored()) == 2)
        self.close(a)
        self.conn.execute("UPDATE people SET active = false WHERE employee_id = 'left the company'")
        # a face of another recogniser under a label in use, and one that is kept but has no label
        person = self.rows("SELECT id FROM people WHERE employee_id = 'stays'")[0][0]
        self.conn.execute("INSERT INTO face_templates (person_id, model, label, template) VALUES (%s, 'rec_other', 1, "
                          "'\\x00'), (%s, %s, NULL, '\\x00')", (person, person, MODEL))
        b = self.bridge()
        v = b.viewer()
        v.wait(event("name", label=1, name="stays"))
        until(lambda: self.faces(b)["state"] == "ready")
        self.assertEqual([c.split()[1] for c in b.controls() if c.startswith("G ")], ["1"])
        self.assertEqual(self.faces(b)["stored"], 1)
        # storing under that label again leaves the other recogniser's row alone
        enroll(v, 1, 1, 1, "stays")
        until(lambda: self.opened("template", 1) == fake.face_row(1, 1))
        self.assertEqual(len(self.rows("SELECT 1 FROM face_templates WHERE model = 'rec_other' AND label = 1")), 1)

    def test_audit_log_has_no_face(self):
        a = self.bridge()
        v = a.viewer()
        v.wait(result(1), 15)      # both cameras are online
        enroll(v, 0, 1, 7, "E1001")
        until(lambda: self.stored())
        v.raw('{"op":"forget","label":7}')
        until(lambda: not self.stored())
        lines = self.rows("SELECT action, detail FROM audit_log WHERE action LIKE 'face_templates.%' ORDER BY id")
        self.assertEqual([a for a, _ in lines], ["face_templates.INSERT", "face_templates.DELETE"])
        for _, detail in lines:
            self.assertEqual(sorted(detail), ["created_at", "id", "image_h", "image_w", "label", "model", "person_id"])


class NotKept(WithDatabase):
    def enrol_one(self, b, name="E1"):
        v = b.viewer()
        v.wait(result(1), 15)      # both cameras are online
        enroll(v, 0, 1, 7, name)
        self.assertEqual(v.wait(event("name", label=7))["name"], name)      # the session itself goes on as before
        v.wait(lambda m: result(0)(m) and label_of(m, 1) == 7)
        return v

    def test_no_key(self):
        b = self.bridge(key=None)
        self.assertEqual(self.faces(b)["state"], "no key")
        self.enrol_one(b)
        self.assertIn("FP_FACE_KEY", self.close(b))
        self.assertEqual(self.stored(), [])

    def test_wrong_key(self):
        a = self.bridge()
        self.enrol_one(a)
        until(lambda: self.stored())
        self.close(a)
        b = self.bridge(key="not the key")
        f = until(lambda: self.faces(b)["state"] == "wrong key" and self.faces(b))
        self.assertEqual(f["stored"], 0)
        v = b.viewer()
        v.wait(result(1), 15)      # both cameras are online
        self.assertEqual(label_of(v.wait(result(0)), 1), -1)
        self.assertEqual([c for c in b.controls() if c.startswith("G ")], [])
        # nothing is stored under the other key either: the stored face is still the first one
        enroll(v, 0, 2, 7, "E2")
        v.wait(event("name", label=7, name="E2"))
        log = self.close(b)
        self.assertIn("is not kept", log)
        self.assertNotIn("not the key", log)
        self.assertEqual(self.stored(), [(7, "E1", MODEL)])
        self.assertEqual(self.opened("template", 7), fake.face_row(0, 1))

    def test_fastpipe_built_before_this(self):
        b = self.bridge(FAKE_OLD_ENROLL="1")
        self.enrol_one(b)
        self.assertIn("Build fastpipe again", self.close(b))
        self.assertEqual(self.stored(), [])

    def test_tables_without_migration_002(self):
        self.conn.execute("DROP INDEX face_templates_label")
        self.conn.execute("ALTER TABLE face_templates DROP COLUMN label")
        b = self.bridge()
        f = until(lambda: self.faces(b)["state"] == "old tables" and self.faces(b))
        self.assertIn("migrate.py", f["detail"])
        self.enrol_one(b)

    def test_database_away(self):
        b = Bridge(cameras=[{"url": GATE, "id": "gate"}, {"url": LOBBY, "id": "lobby"}],
                   env={"FP_DB": "postgresql://nobody@127.0.0.1:1/none?connect_timeout=2", "FP_FACE_KEY": KEY})
        self.bridges.append(b)
        v = self.enrol_one(b)
        self.assertEqual(until(lambda: self.faces(b)["state"] == "connecting" and self.faces(b))["waiting"], 1)
        # the bridge's own copy still serves a pipeline that starts again
        at = len(b.controls())
        with open(b.pidfile) as f:
            os.kill(int(f.read()), signal.SIGKILL)
        self.assertEqual(v.wait(event("name", label=7), 30)["name"], "E1")
        until(lambda: [c for c in b.controls(at) if c.startswith("G 7 ")])
        self.assertEqual(b.get("/readyz")[0], 200)


class Role(WithDatabase):
    """What a login in fp_service may do: what faces.py does, and no more."""

    def refused(self, statements):
        for s in statements:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=s):
                self.conn.execute(s)

    def test_fp_service(self):
        self.conn.execute("INSERT INTO people (employee_id, name) VALUES ('E0', 'somebody')")
        self.conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('a', 'x', 'admin')")
        self.conn.execute("SET ROLE fp_service")
        store = faces_mod.Faces.__new__(faces_mod.Faces)
        store.key, store.model = KEY, MODEL
        store._crypt = psycopg.sql.Identifier(self.crypt)
        store._write(self.conn, ("save", 3, "E0", b"r" * 1024, b"picture", 112, 112))
        store._write(self.conn, ("save", 4, "E9", b"s" * 1024, None, 0, 0))
        self.assertEqual(self.stored(), [(3, "E0", MODEL), (4, "E9", MODEL)])
        self.assertEqual(self.opened("template", 3), b"r" * 1024)
        store._write(self.conn, ("forget", 3))
        self.assertEqual(self.stored(), [(4, "E9", MODEL)])
        self.conn.execute("UPDATE people SET name = name")         # migration 004: the name, and only the name
        self.refused(["UPDATE people SET active = false", "UPDATE people SET employee_id = 'x'", "DELETE FROM people",
                      "UPDATE face_templates SET label = 9",
                      "SELECT * FROM users", "SELECT * FROM audit_log", "SELECT * FROM sightings",
                      "DELETE FROM cameras", "TRUNCATE face_templates"])


def add_person(port, photo, who=None, name=None, query="", header=True):
    """POST /people; returns (status, JSON answer)."""
    h = {"X-FP-Upload": "1"} if header else {}
    if who is not None:
        h["X-FP-Employee-Id"] = urllib.parse.quote(who)
    if name is not None:
        h["X-FP-Person-Name"] = urllib.parse.quote(name)
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        c.request("POST", "/people" + query, body=photo, headers=h)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def a_photo():
    """A PNG file made by ffmpeg, or None without ffmpeg."""
    if not shutil.which("ffmpeg"):
        return None
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240", "-frames:v", "1",
                           "-f", "image2pipe", "-c:v", "png", "-"], stdout=subprocess.PIPE)
    return made.stdout if made.returncode == 0 and made.stdout.startswith(b"\x89PNG") else None


class PeopleRefused(unittest.TestCase):
    """POST /people where it stops before any photo is read: runs anywhere."""

    def test_no_database_no_header_fixed_list(self):
        b = Bridge()
        try:
            self.assertEqual(add_person(b.port, b"x", "E1", "A", header=False)[0], 403)
            self.assertEqual(add_person(b.port, b"x", "E1", "A")[0], 503)       # no FP_DB: nowhere to keep a person
        finally:
            b.close()
        b = Bridge(cameras=[{"url": GATE}])
        try:
            self.assertEqual(add_person(b.port, b"x", "E1", "A")[0], 409)
        finally:
            b.close()


@unittest.skipIf(NO_DB, NO_DB)
class People(WithDatabase):
    """POST /people with the stand-in pipeline, which shows two faces in whatever it is given."""

    def test_person_from_a_photo(self):
        photo = a_photo()
        if photo is None:
            self.skipTest("needs an ffmpeg that writes PNG")
        b = Bridge(env={"FP_DB": self.dsn, "FP_FACE_KEY": KEY})
        self.bridges.append(b)
        until(lambda: self.faces(b)["state"] == "ready")
        self.assertEqual(add_person(b.port, photo, "E1001")[0], 400)                    # no name
        self.assertEqual(add_person(b.port, photo, "E1001", "x" * 201)[0], 400)
        self.assertEqual(add_person(b.port, b"GIF89a....", "E1001", "Alex Ng")[0], 415)
        status, r = add_person(b.port, photo, "E1001", "Alex Ng")
        self.assertEqual(status, 422)                                                   # two faces
        self.assertIn("2 faces", r["error"])
        self.assertEqual(self.rows("SELECT count(*) FROM people"), [(0,)])
        status, r = add_person(b.port, photo, "E1001", "Zoë Ng", "?largest=1")
        self.assertEqual((status, r), (200, {"employee_id": "E1001", "name": "Zoë Ng", "label": 0}))
        until(lambda: self.rows("SELECT employee_id, name FROM people") == [("E1001", "Zoë Ng")])
        self.assertEqual(self.stored(), [(0, "E1001", MODEL)])
        self.assertEqual(len(self.opened("template", 0)), 1024)
        # the same person again: the name is replaced, the face stays in its row
        self.assertEqual(add_person(b.port, photo, "E1001", "Zoe Ng", "?largest=1")[1]["label"], 0)
        until(lambda: self.rows("SELECT employee_id, name FROM people") == [("E1001", "Zoe Ng")])
        self.assertEqual(self.stored(), [(0, "E1001", MODEL)])
        # the stand-in shows the same face in every video: it is known now, so nobody else gets it
        status, r = add_person(b.port, photo, "E1002", "Pat Lee", "?largest=1")
        self.assertEqual(status, 422)
        self.assertIn("another name", r["error"])
        self.assertEqual(self.rows("SELECT count(*) FROM people"), [(1,)])
        self.assertNotIn("Ng", b.log())                                                 # no name in the log
        self.assertNotIn("E1001", b.log())


@unittest.skipIf(NO_DB, NO_DB)
class SeveralFaces(WithDatabase):
    """What the page's "Add a person" sends: faces of one person, combined into one gallery row."""

    def test_combine(self):
        one = struct.pack("<512e", *([1.0] + [0.0] * 511))
        two = struct.pack("<512e", *([0.0, 1.0] + [0.0] * 510))
        mean = struct.unpack("<512e", combine([one, two]))
        self.assertAlmostEqual(mean[0], 0.5 ** 0.5, places=3)
        self.assertAlmostEqual(sum(v * v for v in mean), 1.0, places=3)     # length 1: a dot product is a cosine
        self.assertEqual(combine([one]), one)
        self.assertEqual(len(combine([fake.face_row(0, 1), fake.face_row(1, 2)])), 1024)     # any bytes

    def test_one_person_one_row(self):
        b = self.bridge()
        v = b.viewer()
        v.wait(result(1), 15)
        say = {"op": "enroll", "name": "E7", "combine": True}
        v.raw(json.dumps(dict(say, cam=0, track=1, label=4, person_name=" Asha Rao ")))
        first = v.wait(event("enrolled", cam=0, track=1, label=4))
        self.assertNotIn("into", first)
        v.raw(json.dumps(dict(say, cam=1, track=2, label=5)))
        second = v.wait(event("enrolled", cam=1, track=2, label=5))
        self.assertEqual((second["into"], second["combined"]), (4, 2))
        mean = combine([fake.face_row(0, 1), fake.face_row(1, 2)])
        until(lambda: self.stored() == [(4, "E7", MODEL)] and self.opened("template", 4) == mean)
        self.assertEqual(self.opened("image", 4)[:4], b"\x89PNG")           # the first face's picture is kept
        self.assertEqual(self.rows("SELECT employee_id, name FROM people"), [("E7", "Asha Rao")])
        with open(b.ctl) as f:
            control = f.read().splitlines()
        self.assertIn("G 4 " + base64.b64encode(mean).decode(), control)    # the pipeline has the combined row
        self.assertIn("G 5 -", control)                                     # and the spare one is empty again
        enroll(v, 0, 1, 6, "E8")                                            # without "combine": a row of its own
        until(lambda: self.stored() == [(4, "E7", MODEL), (6, "E8", MODEL)])
        with urllib.request.urlopen(f"http://127.0.0.1:{b.port}/enroll", timeout=10) as r:
            self.assertIn(b'id="guided"', r.read())
        self.assertNotIn("Asha", b.log())


class Recording(WithDatabase):
    """FP_RECORD_DB: the bridge runs the recorder itself. No recorder.py is started and nothing asks GET /presence."""

    def test_the_bridge_writes_the_stays_itself(self):
        b = self.bridge(FP_RECORD_DB=self.dsn, REC_POLL_S="0.5")

        def stays():
            return self.rows("SELECT c.cam_id FROM sightings s JOIN cameras c ON c.id = s.camera_id UNION ALL "
                             "SELECT c.cam_id FROM unknown_visits u JOIN cameras c ON c.id = u.camera_id")
        until(lambda: {c for c, in stays()} == {"gate", "lobby"}, 30)       # the stand-in shows faces at both
        self.assertIn("FP_RECORD_DB", b.log())
        self.assertIn("[recorder] connected", b.log())

        def newest():
            return self.rows("SELECT max(last_seen) FROM (SELECT last_seen FROM sightings UNION ALL "
                             "SELECT last_seen FROM unknown_visits) t")[0][0]
        first = newest()
        until(lambda: newest() > first, 15)                                 # and goes on
        self.assertGreater(self.rows("SELECT count(*) FROM camera_events")[0][0], 0)


class Png(unittest.TestCase):
    @unittest.skipIf(NO_DB and "psycopg" not in sys.modules, "faces.py needs psycopg")
    def test_png(self):
        rgb = os.urandom(5 * 3 * 3)
        p = faces_mod.png(rgb, 5, 3)
        self.assertEqual(p[:8], b"\x89PNG\r\n\x1a\n")
        at, seen, data = 8, [], b""
        while at < len(p):
            n, tag = struct.unpack(">I4s", p[at:at + 8])
            body = p[at + 8:at + 8 + n]
            self.assertEqual(struct.unpack(">I", p[at + 8 + n:at + 12 + n])[0], zlib.crc32(tag + body))
            seen.append(tag)
            data += body if tag == b"IDAT" else b""
            if tag == b"IHDR":
                self.assertEqual(struct.unpack(">IIBBBBB", body), (5, 3, 8, 2, 0, 0, 0))
            at += 12 + n
        self.assertEqual(seen, [b"IHDR", b"IDAT", b"IEND"])
        lines = zlib.decompress(data)
        self.assertEqual(b"".join(lines[y * 16 + 1:(y + 1) * 16] for y in range(3)), rgb)
        self.assertEqual({lines[y * 16] for y in range(3)}, {0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
