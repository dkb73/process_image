-- The search HTTP process can read the fields in its response, but cannot
-- write rows or read camera URLs, snapshots, face templates or users.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fp_person_search') THEN
        CREATE ROLE fp_person_search NOLOGIN;
    END IF;
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO fp_person_search', current_schema());
END $$;

GRANT SELECT (id, employee_id, name) ON people TO fp_person_search;
GRANT SELECT (id, cam_id, zone_id) ON cameras TO fp_person_search;
GRANT SELECT (id, name) ON zones TO fp_person_search;
GRANT SELECT (person_id, camera_id, region, first_seen, last_seen) ON sightings TO fp_person_search;
GRANT SELECT (person_id, cam_id, zone, region, last_seen) ON person_last_seen TO fp_person_search;
