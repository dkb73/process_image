#!/usr/bin/env python3
"""Read-only person lookup over HTTP. Run beside PostgreSQL or point FP_SEARCH_DB at it.

    GET /people/<employee ID or part of a name>         where the person is, and today's stays
    GET /people/<...>?day=2026-12-05                    the same, with the stays of that day

The answer says where the person was seen last and whether that is now (`here_now`), and lists the stays of the
day, oldest first. A day is a day of the database's time zone.

Environment:
  FP_SEARCH_DB     PostgreSQL address; a login in the role fp_person_search is enough
  FP_SEARCH_PORT   port on 127.0.0.1 (default 8766)
  FP_SEARCH_NOW_S  a person seen within this many seconds is here now (default 15). It must be longer than the
                   recorder's batch (REC_POLL_S, 5) plus the 2 seconds the bridge waits, or nobody is ever here
"""

import json
import os
import re
import sys
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

import psycopg
from psycopg.rows import dict_row


NOW_S = float(os.environ.get("FP_SEARCH_NOW_S", "15"))
MAX_STAYS = 2000        # stays in one answer at most; `has_more` says that there were more


def day_asked(query):
    """The day of ?day=YYYY-MM-DD as a datetime.date, or None when no day is given. ValueError when it is not one."""
    given = parse_qs(query, keep_blank_values=True).get("day")
    if given is None:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", given[0]):      # fromisoformat alone also takes 20261205
        raise ValueError(given[0])
    return date.fromisoformat(given[0])


def lookup(dsn, term, day=None):
    """Return an HTTP status and a JSON-ready body, using one database snapshot. `day` is the day (datetime.date)
    whose stays are wanted; without one, today."""
    with psycopg.connect(dsn, connect_timeout=3, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        person = conn.execute(
            "SELECT id, employee_id, name FROM people WHERE employee_id = %s", (term,)
        ).fetchone()
        if person is None:
            matches = conn.execute(
                """SELECT id, employee_id, name FROM people
                   WHERE strpos(lower(name), lower(%s)) > 0
                   ORDER BY lower(name), employee_id LIMIT 21""",
                (term,),
            ).fetchall()
            if not matches:
                return 404, {"error": "person_not_found"}
            if len(matches) > 1:
                return 409, {
                    "error": "ambiguous_name",
                    "matches": [{"employee_id": row["employee_id"], "name": row["name"]} for row in matches[:20]],
                    "has_more": len(matches) > 20,
                }
            person = matches[0]

        person_id = person.pop("id")
        today = conn.execute(
            "SELECT CURRENT_DATE AS day, current_setting('TimeZone') AS time_zone"
        ).fetchone()
        day = day or today["day"]
        last_seen = conn.execute(
            """SELECT cam_id, zone, region, last_seen, last_seen >= now() - %s::interval AS here_now
               FROM person_last_seen WHERE person_id = %s""",
            (timedelta(seconds=NOW_S), person_id),
        ).fetchone()
        stays = conn.execute(
            """SELECT c.cam_id, z.name AS zone, s.region, s.first_seen, s.last_seen
               FROM sightings s
               JOIN cameras c ON c.id = s.camera_id
               LEFT JOIN zones z ON z.id = c.zone_id
               WHERE s.person_id = %s
                 AND s.last_seen > %s::date::timestamptz
                 AND s.first_seen < (%s::date + 1)::timestamptz
               ORDER BY s.first_seen, s.last_seen, c.cam_id, s.region
               LIMIT %s""",
            (person_id, day, day, MAX_STAYS + 1),
        ).fetchall()

    here_now = bool(last_seen and last_seen.pop("here_now"))
    if last_seen is not None:
        last_seen["last_seen"] = last_seen["last_seen"].isoformat()
    for stay in stays:
        stay["first_seen"] = stay["first_seen"].isoformat()
        stay["last_seen"] = stay["last_seen"].isoformat()
    return 200, {
        "person": person,
        "last_seen": last_seen,
        "here_now": here_now,
        "date": day.isoformat(),
        "time_zone": today["time_zone"],
        "stays": stays[:MAX_STAYS],
        "has_more": len(stays) > MAX_STAYS,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # The request path contains an employee ID or a name.
        pass

    def send_json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Do not serve a browser using a non-local name that resolves to loopback.
        port = self.server.server_port
        if self.headers.get("Host", "").lower() not in ("127.0.0.1", "localhost", f"127.0.0.1:{port}", f"localhost:{port}"):
            self.send_json(400, {"error": "invalid_host"})
            return
        path, _, query = self.path.partition("?")
        prefix = "/people/"
        if not path.startswith(prefix) or "/" in path[len(prefix):]:
            self.send_json(404, {"error": "not_found"})
            return
        segment = path[len(prefix):]
        try:
            term = unquote(segment, errors="strict").strip()
        except UnicodeDecodeError:
            term = ""
        if not term or "\x00" in term or re.search(r"%(?![a-fA-F0-9]{2})", segment):
            self.send_json(400, {"error": "invalid_search"})
            return
        try:
            day = day_asked(query)
        except ValueError:
            self.send_json(400, {"error": "invalid_date"})
            return
        try:
            status, data = lookup(self.server.dsn, term, day)
        except psycopg.Error as exc:
            # Do not log the connection string or driver details with query data.
            print(f"person search: database request failed ({type(exc).__name__})", file=sys.stderr)
            status, data = 503, {"error": "database_unavailable"}
        self.send_json(status, data)


def main():
    dsn = os.environ.get("FP_SEARCH_DB")
    if not dsn:
        sys.exit("Set FP_SEARCH_DB to the connection string for the person-search database login.")
    port = int(os.environ.get("FP_SEARCH_PORT", "8766"))
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.dsn = dsn
        print(f"person search: listening on http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
