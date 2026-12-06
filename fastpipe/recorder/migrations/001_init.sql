-- Tables, views, audit triggers and roles for the recorder and the dashboard (PostgreSQL 14 or newer).
-- migrate.py runs each file in this folder once, in name order. Never edit a file that has been run somewhere:
-- add the next number.
--
-- Two meanings of "zone":
--   zones.id / cameras.zone_id   a room or area of the site, with one or more cameras
--   sightings.region             an area drawn inside one camera's picture (the pipeline's ZoneID; 0 = none)
--
-- Days in the views are days of the session's time zone (the server's, unless the client sets its own).

CREATE TABLE people (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    employee_id text NOT NULL UNIQUE,       -- the name given to the pipeline's `enroll`; the recorder matches on it
    name        text NOT NULL,
    department  text,
    active      boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE face_templates (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id  bigint NOT NULL REFERENCES people ON DELETE CASCADE,
    model      text NOT NULL,               -- recogniser that made it; templates of different models do not compare
    template   bytea NOT NULL,              -- the embedding, encrypted by the application before it gets here
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE zones (
    id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE
);

CREATE TABLE cameras (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cam_id  text NOT NULL UNIQUE,           -- the pipeline's CamID
    zone_id bigint REFERENCES zones ON DELETE SET NULL,
    role    text CHECK (role IN ('entry', 'exit', 'zone')),
    url     text                            -- may hold the camera's password
);

-- A camera changed state (online, offline, connecting, ...). Without it, "nobody was seen" and "the camera was
-- down" look the same.
CREATE TABLE camera_events (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    camera_id bigint NOT NULL REFERENCES cameras ON DELETE CASCADE,
    at        timestamptz NOT NULL DEFAULT now(),
    state     text NOT NULL,
    detail    text
);
CREATE INDEX camera_events_cam ON camera_events (camera_id, at);

CREATE TABLE users (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username      text NOT NULL UNIQUE,
    password_hash text NOT NULL,
    role          text NOT NULL CHECK (role IN ('admin', 'viewer'))
);

-- An uploaded recording of one camera. Its rows in sightings and unknown_visits carry its id, so processing it
-- again is: delete those rows, store again.
CREATE TABLE recordings (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    camera_id   bigint NOT NULL REFERENCES cameras ON DELETE CASCADE,
    file        text NOT NULL,
    start_time  timestamptz NOT NULL,       -- wall-clock time of the recording's first frame
    status      text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'done', 'failed')),
    error       text,
    uploaded_by bigint REFERENCES users ON DELETE SET NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);

-- One row per stay: a person in one region of one camera, from first_seen up to (not including) last_seen.
-- recording_id is NULL for a live camera. Live rows and each recording's rows are merged apart from each other;
-- the views below put them together.
CREATE TABLE sightings (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id    bigint NOT NULL REFERENCES people ON DELETE CASCADE,
    camera_id    bigint NOT NULL REFERENCES cameras ON DELETE CASCADE,
    region       integer NOT NULL DEFAULT 0,
    first_seen   timestamptz NOT NULL,
    last_seen    timestamptz NOT NULL,
    recording_id bigint REFERENCES recordings ON DELETE CASCADE,
    snapshot     text                       -- path of a picture; nothing fills it yet
);
CREATE INDEX sightings_person ON sightings (person_id, camera_id, region, last_seen);
CREATE INDEX sightings_time ON sightings (first_seen);
CREATE INDEX sightings_recording ON sightings (recording_id) WHERE recording_id IS NOT NULL;

-- One row per visit of faces that were not recognised. `faces` is the most seen in one second.
-- An alert is open while acknowledged_at is NULL.
CREATE TABLE unknown_visits (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    camera_id       bigint NOT NULL REFERENCES cameras ON DELETE CASCADE,
    region          integer NOT NULL DEFAULT 0,
    first_seen      timestamptz NOT NULL,
    last_seen       timestamptz NOT NULL,
    faces           integer NOT NULL,
    recording_id    bigint REFERENCES recordings ON DELETE CASCADE,
    snapshot        text,
    acknowledged_at timestamptz,
    acknowledged_by bigint REFERENCES users ON DELETE SET NULL
);
CREATE INDEX unknown_visits_cam ON unknown_visits (camera_id, region, last_seen);
CREATE INDEX unknown_visits_open ON unknown_visits (first_seen) WHERE acknowledged_at IS NULL;

-- ------------------------------------------------------------------------------------------------------- audit
-- Every change to the tables an admin edits. Written by a trigger, so no application code can forget it, and the
-- roles below cannot change or delete a line.
-- The dashboard says who is acting, once per transaction:  SET LOCAL app.user_id = '<users.id>';
-- Without it (the recorder, psql) user_id is NULL.
CREATE TABLE audit_log (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at      timestamptz NOT NULL DEFAULT now(),
    user_id bigint,                         -- users.id; no foreign key, so the line outlives the user
    action  text NOT NULL,                  -- '<table>.<INSERT|UPDATE|DELETE>'
    row_id  bigint,
    detail  jsonb                           -- the row after the change (before it, for DELETE), without secrets
);
CREATE INDEX audit_log_at ON audit_log (at);

CREATE FUNCTION audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
    r jsonb := to_jsonb(CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END);
BEGIN
    INSERT INTO audit_log (user_id, action, row_id, detail)
    VALUES (nullif(current_setting('app.user_id', true), '')::bigint, TG_TABLE_NAME || '.' || TG_OP,
            (r ->> 'id')::bigint, r - 'password_hash' - 'template' - 'url');
    RETURN NULL;
END $$;

CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON people FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON face_templates FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON zones FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON cameras FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON users FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON recordings FOR EACH ROW EXECUTE FUNCTION audit();
-- only the acknowledgement: the recorder updates these rows every second
CREATE TRIGGER audit AFTER UPDATE OF acknowledged_at ON unknown_visits FOR EACH ROW EXECUTE FUNCTION audit();

-- ------------------------------------------------------------------------------------------------------- views
-- Where each person was seen last.
CREATE VIEW person_last_seen AS
SELECT DISTINCT ON (s.person_id)
       s.person_id, p.employee_id, p.name, c.cam_id, z.name AS zone, s.region, s.last_seen, s.snapshot
FROM sightings s
JOIN people p ON p.id = s.person_id
JOIN cameras c ON c.id = s.camera_id
LEFT JOIN zones z ON z.id = c.zone_id
ORDER BY s.person_id, s.last_seen DESC;

-- Attendance: first time at an entry camera and last time at an exit camera, per person and day.
-- ponytail: the day is the day the person was seen, so a shift over midnight shows as two days, each with half
-- the answer. Group by shift when the site has night shifts.
CREATE VIEW attendance_daily AS
SELECT person_id, employee_id, name, department, day, first_entry, last_exit,
       last_exit - first_entry AS time_on_premises
FROM (SELECT s.person_id, p.employee_id, p.name, p.department,
             s.first_seen::date AS day,
             min(s.first_seen) FILTER (WHERE c.role = 'entry') AS first_entry,
             max(s.last_seen) FILTER (WHERE c.role = 'exit') AS last_exit
      FROM sightings s
      JOIN people p ON p.id = s.person_id
      JOIN cameras c ON c.id = s.camera_id
      WHERE c.role IN ('entry', 'exit')
      GROUP BY s.person_id, p.employee_id, p.name, p.department, s.first_seen::date) a;

-- A person's time in a zone (room) as intervals that do not overlap: stays seen by two cameras of the zone at
-- once, or by a live camera and a recording of it, are joined. Cameras with no zone are one group (zone_id NULL).
CREATE VIEW zone_stays AS
WITH s AS (
    SELECT s.person_id, c.zone_id, s.first_seen, s.last_seen,
           max(s.last_seen) OVER (PARTITION BY s.person_id, c.zone_id ORDER BY s.first_seen, s.last_seen
                                  ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_end
    FROM sightings s
    JOIN cameras c ON c.id = s.camera_id
), g AS (
    SELECT s.*, count(*) FILTER (WHERE prev_end IS NULL OR first_seen > prev_end)
                    OVER (PARTITION BY person_id, zone_id ORDER BY first_seen, last_seen) AS grp
    FROM s
)
SELECT person_id, zone_id, min(first_seen) AS first_seen, max(last_seen) AS last_seen
FROM g
GROUP BY person_id, zone_id, grp;

-- Time per person, day and zone. A stay over midnight is split between its days.
-- ponytail: reads every sighting each time. Keep the daily totals in a table when this gets slow.
CREATE VIEW zone_time_daily AS
SELECT st.person_id, p.employee_id, p.name, d.day::date AS day, st.zone_id, z.name AS zone,
       sum(LEAST(st.last_seen, d.day + interval '1 day') - GREATEST(st.first_seen, d.day)) AS time_present
FROM zone_stays st
CROSS JOIN LATERAL generate_series(date_trunc('day', st.first_seen),
                                   date_trunc('day', st.last_seen - interval '1 microsecond'),
                                   interval '1 day') AS d(day)
JOIN people p ON p.id = st.person_id
LEFT JOIN zones z ON z.id = st.zone_id
GROUP BY st.person_id, p.employee_id, p.name, d.day, st.zone_id, z.name;

-- ------------------------------------------------------------------------------------------------------- roles
-- Two roles nobody logs in as. Give each program a login of its own that is a member of one:
--   CREATE ROLE recorder  LOGIN PASSWORD '...' IN ROLE fp_recorder;
--   CREATE ROLE dashboard LOGIN PASSWORD '...' IN ROLE fp_app;
-- Roles belong to the whole server, so they may be there already.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fp_recorder') THEN CREATE ROLE fp_recorder NOLOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fp_app') THEN CREATE ROLE fp_app NOLOGIN; END IF;
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO fp_recorder, fp_app', current_schema());
END $$;

-- The recorder: adds people and cameras it has not seen, writes stays and camera states. It cannot read
-- templates or users, and cannot delete anything.
GRANT SELECT, INSERT ON people, cameras, camera_events TO fp_recorder;
GRANT SELECT, INSERT, UPDATE ON sightings, unknown_visits TO fp_recorder;
GRANT SELECT ON recordings TO fp_recorder;

-- The dashboard: edits what an admin edits, reads everything, and can only read the audit log.
GRANT SELECT, INSERT, UPDATE, DELETE ON people, face_templates, zones, cameras, users, recordings TO fp_app;
GRANT SELECT, DELETE ON sightings, unknown_visits TO fp_app;
GRANT UPDATE (acknowledged_at, acknowledged_by, snapshot) ON unknown_visits TO fp_app;
GRANT SELECT ON camera_events, audit_log, person_last_seen, attendance_daily, zone_stays, zone_time_daily TO fp_app;
