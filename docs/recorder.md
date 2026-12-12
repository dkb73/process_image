# Recorder: who was where, kept in PostgreSQL

`fastpipe/recorder/recorder.py` takes the service's presence records every 5 seconds and writes one row per stay
into PostgreSQL. The answers survive a restart of the service. It runs inside the service (`FP_RECORD_DB`) or as a
program of its own that reads `GET /presence`. [Person search](#person-search) reads this history over HTTP, for
today or any earlier day, and the dashboard's search shows it. The same folder holds the tables the dashboard will need (people, face templates, cameras, users,
recordings), an audit log kept by the database itself, and database roles. A daily backup is set up for development.

The service uses the same database for the faces it knows: with `FP_DB` and `FP_FACE_KEY` it writes each named
face into `face_templates` and loads them all into the pipeline when it starts
([api.md](api.md#faces-kept-in-a-database-fp_db)). The name given with `enroll` is the person's `employee_id`, so
the recorder's stays and the stored face belong to the same row of `people`.

**Tested** on a Mac with PostgreSQL 17 in Docker: 17 tests against made-up presence records; one run of the service
with the stand-in pipeline (two cameras, one named face), the recorder logged in with the recorder's role only; one
backup restored into an empty database. On 6 December 2026, on a Tesla T4 in the cloud with PostgreSQL 14: the
17 tests, and the recorder beside the real pipeline and the service's stored faces for two minutes (one stand-in
camera, one named person: 4 stays, on the person row the service had made). **Not tested:** a real camera, more
than two minutes of running, the database on another machine, a restore on another server, a time zone other
than UTC.

**Tested, 11 December 2026** (batches, `FP_RECORD_DB`, days in the search, the dashboard's search). On a Mac with
PostgreSQL 17 and the stand-in pipeline: `test_recorder.py` 21 tests, `test_person_search.py` 11, the service's
`test_bridge.py` 72, `test_presence.py` 53, `test_enroll_photo.py` 9, `test_faces.py` 19 of 20 (the one that fails,
`NotKept.test_database_away`, fails the same way without this change). On a Tesla T4 in the cloud, with the image
built from `fastpipe-dev/deploy/Dockerfile`, PostgreSQL 17 and the real pipeline: the service with `FP_RECORD_DB`
and `FP_SEARCH`, no recorder program; one test clip as a camera for two minutes; a stored person the pipeline named
was written as one stay that grew with each batch, and the dashboard showed "Here now" about 6 seconds behind the
live count. A past day and today were shown from rows already there and from made-up rows. With the database's time
zone set to Asia/Kolkata, a day's table showed Indian times and said so; this laptop's two cameras through the camera
test page were written as cameras `0` and `1` with their zones. The code was tidied after that (12 December 2026;
the search takes one day, `?day=`): the Mac tests above were run again and the dashboard's search was checked in a
browser against the stand-in pipeline, not again on the GPU. **Not tested:** a network camera, 1000 people on the
site's machine (the numbers below are from a Mac), more than half an hour of running, the service running the
recorder while the database goes away and comes back on the GPU machine.

## Run it

```bash
docker compose -f fastpipe-dev/recorder/docker-compose.yml up -d     # PostgreSQL on 127.0.0.1:5432, daily backup
pip install -r fastpipe/recorder/requirements.txt
python3 fastpipe/recorder/migrate.py                                 # makes the tables; run again after an update
```

Then record in one of two ways, not both:

```bash
# 1. inside the service: stays are written whenever the service runs. Nothing else to start
FP_RECORD_DB=postgresql://recorder:...@127.0.0.1:5432/fastpipe python3 fastpipe/service/bridge.py

# 2. as a program of its own, beside a service that runs already
python3 fastpipe/recorder/recorder.py
```

Inside the service the recorder is the same code in a thread: it is handed the presence records and the cameras'
states and asks for nothing over HTTP. A database that is away is said in the service's log (the kind of error and the first 200 characters of its
text) and tried again every 5 seconds; the service itself goes on. Run on its own, the recorder says the same on
standard error.

| Setting | Default | Meaning |
|---|---|---|
| `FP_RECORD_DB` | unset | Way 1: the database, in the service's environment. No default: unset means the service records nothing |
| `REC_DB` | `postgresql://postgres:postgres@127.0.0.1:5432/fastpipe` | Way 2: the database. The default is the superuser with a developer's password: see "On site" |
| `REC_BRIDGE` | `http://127.0.0.1:8765` | Way 2: the service |
| `REC_GAP_S` | 60 | Longest absence that still counts as the same stay |
| `REC_POLL_S` | 5 | Seconds between two reads. One read is one batch and one transaction (it was 2 until 11 December 2026) |

**One batch.** The seconds of a batch are joined before anything is written: a person who stood at one camera for
the whole batch costs one statement, not one a second, and the statements of a batch are sent to the database
together. So the newest stay in the database is up to `REC_POLL_S` seconds old, plus the 2 seconds the service
waits before it finishes a second. Measured on a Mac with PostgreSQL 17, 11 December 2026, on a table that already
held 3 million stays: one 5-second batch with 1000 people in view at 20 cameras took 478 ms the old way (one
statement per person and second) and 60 ms now. Not measured on the site's machine.

After a restart the recorder carries on from the newest row; the service keeps 600 seconds, so a recorder that was
down for less loses nothing. The Compose file's own settings (password, time zone, backup folder) are listed at its
top.

### On site

Set `REC_DB_PASSWORD` and `TZ_SITE` before the first start, run `migrate.py` as `postgres`, then give each program
a login of its own:

```sql
CREATE ROLE recorder  LOGIN PASSWORD '...' IN ROLE fp_recorder;
CREATE ROLE dashboard LOGIN PASSWORD '...' IN ROLE fp_app;
CREATE ROLE service   LOGIN PASSWORD '...' IN ROLE fp_service;
CREATE ROLE person_search LOGIN PASSWORD '...' IN ROLE fp_person_search;
```

| Role | May |
|---|---|
| `fp_recorder` | Add people and cameras it has not seen; write stays, unknown visits and camera states. No templates, no users, no deleting |
| `fp_service` | The service (`FP_DB`): add a person it has no row for and set a person's name; read, add and delete face templates. Nothing else |
| `fp_app` | Read everything; edit people, templates, zones, cameras, users and recordings; acknowledge alerts; delete stays. It can read the audit log and not change it |
| `fp_person_search` | Read only the columns needed for lookup, last seen and stays. No writes, templates, snapshots, users or camera URLs |

## Person search

Run `migrate.py` as `postgres` (or the migration user with permission to create roles) to apply
`003_person_search.sql`, then create the `person_search` login above. Give the search process its DSN in
`FP_SEARCH_DB` (not the recorder or owner login):

```bash
pip install -r fastpipe/recorder/requirements.txt
python3 fastpipe/recorder/person_search.py
```

From another terminal:

```bash
curl 'http://127.0.0.1:8766/people/E1001'                                    # where the person is, and today's stays
curl 'http://127.0.0.1:8766/people/Alex%20Ng'
curl 'http://127.0.0.1:8766/people/E1001?day=2026-12-08'                     # the stays of one earlier day
```

| Setting | Default | Meaning |
|---|---|---|
| `FP_SEARCH_DB` | none | The database, with the `person_search` login |
| `FP_SEARCH_PORT` | 8766 | Port on `127.0.0.1` |
| `FP_SEARCH_NOW_S` | 15 | A person seen within this many seconds is "here now". Keep it longer than `REC_POLL_S` plus 2 |

**In the dashboard.** A page cannot ask the search itself: it listens on this machine only and answers its own
address only. Start the service with `FP_SEARCH=http://127.0.0.1:8766` and it passes `GET /search/people/...` on to
the search and the answer back ([api.md](api.md#person-search)). The dashboard's Home screen then has a name box
and a "Now" button with a date picker under it. The service has no login: with `FP_SEARCH` set, whoever can reach
its port can ask where a person was.

Measured with the same 3 million stays (1000 people, 30 days, 100 stays a day each): an answer took 11 ms for
today and 11 ms for a day three days back.

`FP_SEARCH_PORT` defaults to `8766`. The service listens on `127.0.0.1` only. It needs PostgreSQL, not the camera
bridge or a GPU. It has no login of its own for HTTP callers; keep it local, or put it behind an authenticated
application before giving anyone remote access to location history. See the [API contract](api.md#person-search).

## What the recorder writes

| Table | One row is |
|---|---|
| `sightings` | A named person in one region of one camera, from `first_seen` up to `last_seen` |
| `unknown_visits` | Faces that were not recognised, per camera and region; `faces` is the most seen in one second. An alert is open while `acknowledged_at` is empty |
| `camera_events` | An IP camera changed state (`connecting`, `online`, `offline`), read from `GET /readyz` |
| `people`, `cameras` | Made the first time a name or a `CamID` is seen. Fill in the rest from the dashboard |

A name from `/presence` is matched to `people.employee_id`, so give `enroll` the employee's ID as `name`.

"Zone" has two meanings here. `zones` and `cameras.zone_id` are rooms or areas of the site, each with one or more
cameras. `region` is the pipeline's `ZoneID`: an area drawn inside one camera's picture.

## What is there for the dashboard

| Table or view | Purpose |
|---|---|
| `face_templates` | A person's embeddings and the pictures they were made from, encrypted, with the recogniser that made them. A row with a `label` is loaded into the pipeline by the service; one face per `label` and recogniser |
| `users` | Logins with the role `admin` or `viewer` |
| `recordings` | An uploaded recording of one camera, its start time and its state. `Recorder.store(records, recording=<id>)` writes its stays apart from the live ones; deleting the recording deletes them |
| `audit_log` | Every change to people, templates, zones, cameras, users and recordings, and every acknowledged alert. Written by triggers, without passwords, templates, face pictures or camera addresses. `SET LOCAL app.user_id = '<users.id>'` in the transaction says who |
| `person_last_seen` | Camera, zone and time each person was seen last |
| `attendance_daily` | First time at a camera with role `entry`, last time at one with role `exit`, and the time between, per person and day |
| `zone_stays` | A person's time in a zone as intervals that do not overlap |
| `zone_time_daily` | Time per person, day and zone. Two cameras that see the same person at once count once; a stay over midnight is split |

One person's day:

```sql
SELECT c.cam_id, z.name AS zone, s.region, s.first_seen, s.last_seen
FROM sightings s
JOIN people p ON p.id = s.person_id
JOIN cameras c ON c.id = s.camera_id
LEFT JOIN zones z ON z.id = c.zone_id
WHERE p.employee_id = 'E1001'
  AND s.last_seen > '2026-12-03'::timestamptz AND s.first_seen < '2026-12-04'::timestamptz
ORDER BY s.first_seen;
```

## Backups

The Compose file's `backup` service writes `fastpipe-<date>.dump` into `REC_BACKUP_DIR` (default `backups/` beside
the Compose file) when it starts and every 24 hours, and deletes dumps older than 14 days. To restore into an empty
database:

```bash
docker compose -f fastpipe-dev/recorder/docker-compose.yml exec backup \
  pg_restore --no-owner -d <database> /backups/fastpipe-<date>.dump
```

- A dump holds everything, face templates and password hashes included, and any user of the host can read the
  file. Keep the folder private and on another disk.
- A dump does not hold the roles. On a new server create the database roles and logins used on the old server first.

## Limits

- **It is only as good as the recognition.** A person the pipeline does not recognise is counted as an unknown face,
  and most faces are not recognised in practice (see [model-results.md](model-results.md)).
- No pictures: `/presence` carries none, so the `snapshot` columns stay empty.
- Faces come from live video (`enroll`) or from a photo file
  ([service.md](service.md#a-face-from-a-photo-file)); a photo's session is not recorded as a stay. Nothing processes a recording. For recordings the tables are ready and the programs are not written.
- Nothing is ever deleted by age. Snapshots are to be kept 90 days by default; there are none yet.
- The key that encrypts faces is `FP_FACE_KEY` in the service's environment. It is sent to the database with
  each query (pgcrypto encrypts on the server), so keep the connection on the loopback address or under TLS and
  do not log statements with their parameters. Lose the key and the stored faces cannot be opened; there is no
  way yet to change it.
- `attendance_daily` counts by calendar day, so a shift over midnight shows as two days.
- "Here now" is up to `FP_SEARCH_NOW_S` seconds late in both directions: a person who just arrived shows after the
  next batch, and a person who left still shows as here for that long.
- The search finds one person at a time. There is no "who was at this camera" and no "who is in this zone" yet.
- A drawn zone is a number in the database (`region`). Its name and its corners are kept by the service only.
- A camera's state is read every `REC_POLL_S` seconds: a change shorter than that is missed, and `at` is when the
  recorder noticed. While the recorder is down, nothing is noted.
- A new `start` on the service with other cameras under the same `CamID` continues the old camera's rows.
- Each read of `zone_time_daily` goes through every stay. Fine for months of one site; keep daily totals in a table
  when it gets slow.

## Files

Runtime code and migrations are in `fastpipe/recorder/`. Docker Compose and the tests are in `fastpipe-dev/recorder/`.

| File | Purpose |
|---|---|
| `recorder.py` | The recorder: `fold` joins the seconds of a batch, `Recorder.store` writes it, `run` is the loop. A program of its own, or run by the service (`FP_RECORD_DB`) |
| `person_search.py` | Read-only HTTP lookup: where a person is now or was last, and the stays of today or of the days asked for |
| `migrate.py` | Runs the files of `migrations/` that are new to the database |
| `migrations/001_init.sql` | Tables, views, audit triggers, roles. A change goes into a new file with the next number |
| `migrations/002_faces.sql` | For the service's stored faces: `label` and the encrypted picture on `face_templates`, pgcrypto, the role `fp_service` |
| `migrations/003_person_search.sql` | Read-only column grants for `fp_person_search` |
| `migrations/004_person_name.sql` | `fp_service` may set `people.name`, for the service's `POST /people` |
| `docker-compose.yml` | PostgreSQL 17 on the loopback address, and the daily backup |
| `test_recorder.py` | Tests; need a running PostgreSQL and a superuser (`REC_DB`), work in a schema of their own |
| `test_person_search.py` | HTTP tests; set `REC_DB` to a test PostgreSQL superuser DSN to run the database and permission tests too |
| `requirements.txt` | `psycopg` 3 |
