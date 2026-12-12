#!/usr/bin/env python3
"""Person search HTTP tests. Set REC_DB to a test PostgreSQL superuser DSN to also run the database tests."""

import http.client
import json
import os
import sys
import threading
import unittest
import uuid
from contextlib import contextmanager, redirect_stderr
from datetime import date, timedelta
from io import StringIO
from urllib.parse import quote
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fastpipe", "recorder"))
import migrate  # noqa: E402
import person_search  # noqa: E402


@contextmanager
def serve(dsn):
    with person_search.ThreadingHTTPServer(("127.0.0.1", 0), person_search.Handler) as server:
        server.dsn = dsn
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def request(port, path, method="GET", headers=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(method, path, headers=headers or {})
        response = client.getresponse()
        raw = response.read()
        data = json.loads(raw) if response.getheader("Content-Type") == "application/json" else None
        return response.status, response.getheader("Cache-Control"), data
    finally:
        client.close()


class HTTPTest(unittest.TestCase):
    def test_decodes_one_segment_and_does_not_cache(self):
        with patch.object(person_search, "lookup", return_value=(200, {"ok": True})) as lookup, serve("test") as port:
            self.assertEqual(request(port, "/people/" + quote("É / +", safe="")), (200, "no-store", {"ok": True}))
            lookup.assert_called_once_with("test", "É / +", None)       # no day asked for: today

    def test_invalid_routes_and_methods_do_not_query_database(self):
        with patch.object(person_search, "lookup") as lookup, serve("test") as port:
            for path in ("/people/", "/people/%20", "/people/%00", "/people/%FF", "/people/Bad%2"):
                with self.subTest(path=path):
                    self.assertEqual(request(port, path), (400, "no-store", {"error": "invalid_search"}))
            for path in ("/", "/people", "/people/one/two"):
                with self.subTest(path=path):
                    self.assertEqual(request(port, path), (404, "no-store", {"error": "not_found"}))
            self.assertEqual(request(port, "/people/E1", method="POST")[0], 501)
            self.assertEqual(request(port, "/people/E1", headers={"Host": "not-local.example"}),
                             (400, "no-store", {"error": "invalid_host"}))
            lookup.assert_not_called()

    def test_the_day_is_checked_before_the_database_is_asked(self):
        with patch.object(person_search, "lookup", return_value=(200, {})) as lookup, serve("test") as port:
            for query in ("day=2026-13-01", "day=yesterday", "day=20261205", "day="):
                with self.subTest(query=query):
                    self.assertEqual(request(port, "/people/E1?" + query), (400, "no-store", {"error": "invalid_date"}))
            lookup.assert_not_called()
            for query, day in (("day=2026-12-05&x=1", date(2026, 12, 5)), ("x=1", None)):
                with self.subTest(query=query):
                    self.assertEqual(request(port, "/people/E1?" + query)[0], 200)
                    lookup.assert_called_with("test", "E1", day)

    def test_database_error_does_not_expose_details(self):
        log = StringIO()
        with patch.object(person_search, "lookup", side_effect=psycopg.OperationalError("private details")), \
                redirect_stderr(log), serve("test") as port:
            self.assertEqual(
                request(port, "/people/E999"), (503, "no-store", {"error": "database_unavailable"})
            )
        self.assertIn("database request failed", log.getvalue())
        self.assertNotIn("private details", log.getvalue())
        self.assertNotIn("E999", log.getvalue())


@unittest.skipUnless(os.environ.get("REC_DB"), "Set REC_DB for the PostgreSQL tests")
class DatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = psycopg.connect(os.environ["REC_DB"], autocommit=True)
        cls.addClassCleanup(cls.db.close)
        schema_name = "search_" + uuid.uuid4().hex
        schema = sql.Identifier(schema_name)
        cls.db.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        cls.addClassCleanup(cls.db.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        cls.db.execute(sql.SQL("SET search_path TO {}").format(schema))
        cls.db.execute("SET TIME ZONE 'Asia/Kolkata'")
        migrate.apply(cls.db)
        cls.dsn = make_conninfo(
            os.environ["REC_DB"],
            options=f"-c search_path={schema_name} -c timezone=Asia/Kolkata -c role=fp_person_search",
        )
        cls.db.execute(
            """INSERT INTO people (employee_id, name)
               VALUES ('E1001', 'Alex Ng'), ('E1002', 'Alex Ng'), ('E1003', 'E1001'), ('E1004', 'Pat % Lee'),
                      ('E1005', 'Past Person'), ('E1006', 'Seen Just Now')"""
        )
        cls.db.execute("INSERT INTO zones (name) VALUES ('Entrance'), ('Lab')")
        cls.db.execute(
            """INSERT INTO cameras (cam_id, zone_id, url)
               SELECT lower(name), id, 'private' FROM zones"""
        )
        cls.day, cls.start = cls.db.execute("SELECT CURRENT_DATE, CURRENT_DATE::timestamptz").fetchone()

        def stay(employee, camera, region, start, end):
            cls.db.execute(
                """INSERT INTO sightings (person_id, camera_id, region, first_seen, last_seen)
                   SELECT p.id, c.id, %s, %s, %s
                   FROM people p CROSS JOIN cameras c WHERE p.employee_id = %s AND c.cam_id = %s""",
                (region, start, end, employee, camera),
            )

        mid = cls.start
        day = timedelta(days=1)
        hour = timedelta(hours=1)
        stay("E1001", "entrance", 1, mid - 2 * hour, mid)
        stay("E1001", "entrance", 2, mid - hour, mid + hour)
        stay("E1001", "lab", 0, mid + 2 * hour, mid + 3 * hour)
        stay("E1002", "lab", 0, mid + day, mid + day + hour)
        stay("E1005", "entrance", 0, mid - day, mid - hour)
        now = cls.db.execute("SELECT now()").fetchone()[0]
        stay("E1006", "lab", 4, now - timedelta(minutes=5), now)
        server = serve(cls.dsn)
        cls.port = server.__enter__()
        cls.addClassCleanup(server.__exit__, None, None, None)

    def get(self, term, query=""):
        status, cache, data = request(self.port, "/people/" + quote(term, safe="") + query)
        self.assertEqual(cache, "no-store")
        return status, data

    def test_employee_id_wins_and_returns_today_in_site_timezone(self):
        status, data = self.get("E1001")
        self.assertEqual(status, 200)
        self.assertEqual(data["person"], {"employee_id": "E1001", "name": "Alex Ng"})
        self.assertEqual(data["date"], self.day.isoformat())
        self.assertEqual(data["time_zone"], "Asia/Kolkata")
        self.assertEqual(data["last_seen"], {
            "cam_id": "lab", "zone": "Lab", "region": 0,
            "last_seen": self.start.replace(hour=3).isoformat(),
        })
        self.assertEqual([s["region"] for s in data["stays"]], [2, 0])
        self.assertEqual(data["stays"][0]["first_seen"], (self.start - timedelta(hours=1)).isoformat())
        self.assertTrue(data["last_seen"]["last_seen"].endswith("+05:30"))

    def test_case_insensitive_ambiguity_and_literal_name_search(self):
        self.assertEqual(self.get("alex ng"), (409, {
            "error": "ambiguous_name",
            "matches": [{"employee_id": emp, "name": "Alex Ng"} for emp in ("E1001", "E1002")],
            "has_more": False,
        }))
        status, data = self.get("pat %")
        self.assertEqual(status, 200)
        self.assertEqual(data["person"], {"employee_id": "E1004", "name": "Pat % Lee"})
        self.assertIsNone(data["last_seen"])
        self.assertEqual(data["stays"], [])
        self.assertEqual(self.get("not here"), (404, {"error": "person_not_found"}))

    def test_last_seen_can_be_older_than_today_and_today_excludes_tomorrow(self):
        status, data = self.get("Past Person")
        self.assertEqual(status, 200)
        self.assertEqual(data["last_seen"]["last_seen"], (self.start - timedelta(hours=1)).isoformat())
        self.assertEqual(data["stays"], [])
        self.assertEqual(self.get("E1002")[1]["stays"], [])

    def test_here_now_is_a_person_seen_in_the_last_seconds(self):
        data = self.get("E1006")[1]
        self.assertIs(data["here_now"], True)
        self.assertEqual((data["last_seen"]["cam_id"], data["last_seen"]["region"]), ("lab", 4))
        self.assertIs(self.get("E1005")[1]["here_now"], False)      # seen last yesterday
        self.assertIs(self.get("E1004")[1]["here_now"], False)      # never seen

    def test_a_past_day(self):
        yesterday = (self.day - timedelta(days=1)).isoformat()
        data = self.get("E1001", f"?day={yesterday}")[1]
        self.assertEqual(data["date"], yesterday)
        self.assertEqual([s["region"] for s in data["stays"]], [1, 2])      # the second one goes on past midnight
        self.assertIs(data["has_more"], False)
        self.assertEqual(self.get("E1005", f"?day={yesterday}")[1]["stays"][0]["cam_id"], "entrance")
        self.assertEqual(self.get("E1001", "?day=2020-01-01")[1]["stays"], [])
        self.assertEqual(self.get("E1001", "?day=2026-02-30")[0], 400)

    def test_a_long_answer_is_cut_and_says_so(self):
        with patch.object(person_search, "MAX_STAYS", 1):
            data = self.get("E1001")[1]
        self.assertEqual(([s["region"] for s in data["stays"]], data["has_more"]), ([2], True))

    def test_role_cannot_write_or_read_sensitive_columns(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            for statement in (
                "UPDATE people SET name = 'no'",
                "SELECT url FROM cameras",
                "SELECT snapshot FROM person_last_seen",
                "SELECT snapshot FROM sightings",
                "SELECT template FROM face_templates",
                "SELECT password_hash FROM users",
            ):
                with self.subTest(statement=statement), self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)


if __name__ == "__main__":
    unittest.main()
