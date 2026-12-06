#!/usr/bin/env python3
"""Brings the database up to date: runs each file of migrations/ that has not been run yet, in name order, each in
a transaction of its own (needs psycopg 3).

Run it as the database's owner before the recorder or the dashboard starts, and again after every update:

    REC_DB=postgresql://postgres:<password>@127.0.0.1:5432/fastpipe python3 migrate.py
"""
import os
import sys

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))


def apply(conn):
    """Run the files that are new to this database. Returns their names."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, "
                 "at timestamptz NOT NULL DEFAULT now())")
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
    ran = []
    folder = os.path.join(HERE, "migrations")
    # not the hidden files a copy from a Mac leaves beside each file (._001_init.sql)
    for name in sorted(f for f in os.listdir(folder) if f.endswith(".sql") and not f.startswith(".")):
        if name in done:
            continue
        with open(os.path.join(folder, name)) as f, conn.transaction():
            conn.execute(f.read())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (name,))
        ran.append(name)
    conn.commit()
    return ran


if __name__ == "__main__":
    with psycopg.connect(os.environ.get("REC_DB", "postgresql://postgres:postgres@127.0.0.1:5432/fastpipe")) as c:
        print("ran:", ", ".join(apply(c)) or "nothing, the database is up to date")
    sys.exit(0)
