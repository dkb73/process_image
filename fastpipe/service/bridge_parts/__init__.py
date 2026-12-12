"""The parts of bridge.py. Start reading in bridge.py: it describes what the service offers and holds main().

core/       config.py     the settings, read from the environment
            log.py        the log, and the rule that no camera address reaches it
            state.py      what exists while the bridge runs: clients, the session, presence records, the face store
cameras/    source.py     what a client may name as a camera: an address, a clip, an upload, a slot
            files.py      clips and uploads: files played as cameras
            zones.py      zones, checked, and their control line
            listfile.py   the camera list file (FP_CAMERAS): checked, read, written
sessions/   session.py    Session: one run of fastpipe, and what it knows
            process.py    starting and stopping fastpipe, its camera pipes and control lines
            output.py     what fastpipe prints: results, events, its log
            video.py      a camera's video on its way to the clients
            enroll.py     faces and names: enroll, forget, the faces kept in the database
            photo.py      a face from a photo, stored through a slot no client sees
            recording.py  FP_RECORD_DB: the recorder, run by the bridge itself
            slots.py      a slot's camera and zones
            control.py    ending the session; the "session" event
standing/   run.py        the standing session (FP_CAMERAS): started by the bridge, started again when it exits
            edit.py       clients change the camera list (FP_CAMERAS_EDIT)
health/     gpu.py        is a GPU visible (nvidia-smi)
            selfcheck.py  FP_SELFCHECK: load the engines once at start
            checks.py     the binary, its libraries, the engines, the thresholds
            readiness.py  GET /readyz: every check, and the state of the session
web/        handler.py    the HTTP handler, made of the routes below
            replies.py    a file or JSON as the answer
            pages.py      GET: the page, the dashboard, /clips, /config, /presence, the probes
            posts.py      POST /upload
            people.py     POST /people
            search.py     GET /search/people/...: passed on to the person search (FP_SEARCH)
            ws_route.py   GET /ws: one client, from connect to disconnect
            websocket.py  the WebSocket protocol on a connection
            client.py     one client and its send queue
            commands.py   the "op" messages of a client
            start.py      the start command
            photo.py      the enroll_photo command
"""
