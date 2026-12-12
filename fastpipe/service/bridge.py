#!/usr/bin/env python3
"""Bridge between the browser test page and the GPU pipeline (runs in WSL next to fastpipe; standard library only).

Browser --WebSocket--> bridge --one pipe per camera--> fastpipe --stdout JSON lines--> bridge --WebSocket--> browser
IP camera --RTSP--> fastpipe (the bridge only passes the address on)

  GET /            the test page (index.html)
  GET /dashboard/  operator dashboard (dashboard/index.html and static assets)
  GET /enroll      the same page with "Add a person": several faces of one person, taken while the head turns
  GET /clips       JSON list of test clips on the laptop
  GET /clip/<name> one test clip (byte ranges supported)
  GET /ws          WebSocket
      text   {"op":"start","cams":N,"zoom":0.5} | {"op":"start","sources":[null,"rtsp://...",{"url":"rtsp://...","id":"gate"}]}
             A source is null (frames are pushed), an address, or an object with "id" (optional) and one of "url",
             "clip" (the name of a file in FP_CLIPS: {"clip":"door.mp4"}) or "upload" (an id POST /upload gave:
             {"upload":"<32 hex>.mp4"}). The pipeline plays a clip or an upload as a camera and starts it again at its end.
             "record":false keeps the session out of GET /presence.
             {"op":"camera","cam":i,"url":"rtsp://..."|null,"id":"gate"}      attach or detach a camera while running
                                                          (or "clip":... / "upload":... in place of "url")
             {"op":"zones","cam":i,"zones":[{"id":1,"name":"Door","pts":[[x,y],...]}]}
             {"op":"enroll","cam":i,"track":t,"label":l,"name":"Asha"} | {"op":"stop"}
                                                          "person_name":"Asha Rao" (optional, with FP_DB): the person's
                                                          name in the database, where "name" is the employee ID
                                                          "combine":true (optional): a later face of the same "name",
                                                          sent with another free label, is not kept as a row of its
                                                          own: the person's row becomes the mean of all their faces,
                                                          and "enrolled" then carries "into" (that row) and "combined"
                                                          (how many faces are in it)
             {"op":"forget","label":l}                    the face stored under that label is dropped
             {"op":"enroll_photo","upload":"<32 hex>.mp4","name":"E1001","largest":false}
                                                          a face from a photo, with no camera named. The upload is a
                                                          short video of the one picture (enroll_photo.py makes it).
                                                          It is played in a slot of fastpipe's that no client sees
                                                          (every session a client starts has one: the number after
                                                          its last camera), and the face found there is stored under
                                                          "name", in the label that name has or the lowest free one.
                                                          "largest":true takes the largest of several faces. It works
                                                          in the session this client started, else in the one that
                                                          runs, whoever started it; with none running the bridge
                                                          starts one with no cameras, which is this client's. Answer,
                                                          always: {"event":"photo","state":"stored","upload":...,
                                                          "name":...,"label":l} or "state":"refused" with "detail".
                                                          One photo at a time. Not with FP_CAMERAS. The rules are in
                                                          bridge_parts/sessions/photo.py
             {"op":"video","cam":i,"on":true|false}       take, or stop taking, the video of a camera (see FP_VIDEO)
             {"op":"results","on":true|false}             take, or stop taking, frame-result JSON on this socket
                                                          (default on); reply: {"event":"results","on":true|false}
             {"op":"camera_add","url":"rtsp://...","id":"gate"} | {"op":"camera_remove","cam":i}
                                                          change the camera list (only with FP_CAMERAS_EDIT, below)
      binary [u8 cam][u8 key][u16 0][u32 frame number] + one H.264 access unit (Annex B), for cameras with no address
      back   fastpipe's result and event lines, unchanged (never its "video" lines), plus
             {"event":"log"|"stopped"|"error"|"video"|"session"|"zones_set"|"name"|"cameras_saved"|"photo",...}
             Every client learns the video mode (FP_VIDEO): "video":"drawn"|"raw" is in fastpipe's "ready" event and in
             the "session" event. The answer to op video is {"event":"video","cam":i,"state":"on"|"off"|"rejected",
             "drawn":true|false,"detail":...}. If fastpipe cannot make the picture for a camera, its subscribers get
             {"event":"video","cam":i,"state":"off","drawn":...,"detail":<why>} and a later "on" for it is rejected.
             binary: about a second of a subscribed camera's video, the file fastpipe wrote ("FPV1" ...), unchanged.
             Byte 5 of the file is the codec: 1 = H.264; with bit 0x80 set (0x81) the boxes, names and zone outlines
             are drawn in the picture (FP_VIDEO=drawn), without it the camera's own video is sent (FP_VIDEO=raw).
             A message that cannot be carried out is answered with {"event":"error","message":...}; the
             connection stays.
  POST /upload     the raw bytes of a video file, which a session can then play as a camera ({"upload":id}). Headers:
                   X-FP-Upload: 1 (required, else 403: a custom header cannot be sent by another site's page without a
                   preflight, which this server does not answer), Content-Length (required, 411; at most FP_UPLOAD_MAX_MB,
                   413), X-FP-Name: the file's own name, used for its extension only (mp4, m4v, mov, mkv, webm, ts, h264,
                   h265; mp4 when the header is absent, 415 for any other). Answer {"upload":"<32 hex>.<ext>","bytes":n}.
                   409 when the service runs a standing session (FP_CAMERAS), or 8 uploads are stored and a running
                   session uses all of them (otherwise the oldest one no session uses is deleted to make room). 400 for
                   an empty body, a bad length or a body that ends early. An upload is deleted when the session that uses
                   it ends, and everything left in <FP_PIPES>/uploads is deleted when the bridge starts.
  POST /people     add a person from a photo: the body is a JPEG or PNG file (at most 10 MB) that shows one face. Headers:
                   X-FP-Upload: 1 (required, as for /upload), Content-Length, X-FP-Employee-Id (1 to 60 characters) and
                   X-FP-Person-Name (1 to 200), both percent-encoded UTF-8. ?largest=1 takes the largest face of several.
                   The bridge makes the photo into a short video (the ffmpeg program) and stores the face found in it
                   with the enroll_photo command (enroll_photo.py), then writes the name to the database.
                   Answer {"employee_id":...,"name":...,"label":n}. 422 with the reason when the photo is not used (no
                   face, several faces, a face already known under another name). 409 when the service runs a standing
                   session (FP_CAMERAS) or a session is running. 503 without a ready face store (FP_DB, FP_FACE_KEY) or
                   without ffmpeg. 400, 403, 411, 413, 415 as for /upload. Needs migration 004 of fastpipe/recorder.
  GET /config      what the page may rely on before it starts a session:
                   {"video":"drawn"|"raw","uploads":true|false,"upload_max_mb":512,"standing":true|false}
                   (uploads is false when the service runs a standing session)
  GET /presence    who is in each camera and zone, one record per second (presence.py has the rules):
                   [{"CamID":"0","ZoneID":"1","Time_stamp":"2026-12-03T10:15:42Z","Users":["Asha"],"Unknown":2},...]
                   ?since=<unix seconds> for every second from then on (default: the newest finished second),
                   ?cam=<CamID> and ?zone=<ZoneID> to filter
  GET /search/people/<ID or name>   passed on to the person search at FP_SEARCH (bridge_parts/web/search.py)
  GET /healthz     liveness: 200 while the bridge answers. No GPU call
  GET /readyz      readiness: 200 when a session can run (binary, engines, thresholds, GPU, running session), else 503.
                   The JSON body lists every check. The rules are above readiness() in bridge_parts/health/readiness.py.

Who gets a session's output:
  Without FP_CAMERAS, a session belongs to the WebSocket that sent start and ends with it. Nobody else sees it.
  With FP_CAMERAS=<file> the bridge runs one standing session by itself, from that file:
      [{"url":"rtsp://...","id":"gate","zones":[{"id":1,"name":"Door","pts":[[x,y],...]}]}, ...]   (id, zones optional)
  fastpipe is started again whenever it exits (run_standing has the timing). Every WebSocket is a viewer: it gets one
  "session" event that describes the session, then events and, by default, every frame result. A viewer may send
  results, zones, enroll, forget and video; start, stop and camera are refused. Viewers come and go without touching the session.
  With FP_CAMERAS_EDIT=1 as well, the file is the bridge's to write: a viewer may add a camera (camera_add) and remove
  one (camera_remove), and the zones a viewer sets are saved too. After each change of the list the bridge writes the
  file and starts fastpipe again from it (the rules are above edit_cameras). The file may then be missing or hold an
  empty list: the bridge waits for the first camera. Addresses are taken and never given back.

Environment: FP_PORT, FP_HOST (address to listen on, default loopback), FP_BIN, FP_ENGINES, FP_REC, FP_CLIPS, FP_PIPES,
FP_MAX_CAMS (camera slots one session may ask for, default 16, at most 64),
FP_VIDEO (drawn, the default: fastpipe draws the boxes, names and zones into the video and encodes it again, for every
camera slot, pushed frames included; raw: the camera's own video as it came, IP cameras only, the page draws the boxes),
FP_UPLOAD_MAX_MB (largest POST /upload body, default 512), FP_START_GRACE_S, FP_STALL_S,
FP_GPU_CACHE_S, FP_GPU_TIMEOUT_S, FP_SELFCHECK, FP_SELFCHECK_TIMEOUT_S,
FP_CAMERAS (the camera list of the standing session), FP_CAMERAS_EDIT (set: clients may change that list and the
bridge writes the file), FP_RESTART_OK_S (see run_standing, default 60),
FP_WATCH_STDIN (set: stop when the bridge's own input closes; wsl_run.sh sets it),
FP_DB and FP_FACE_KEY (keep the faces in PostgreSQL: see "Faces" below),
FP_RECORD_DB (a PostgreSQL address: the bridge runs the recorder itself, bridge_parts/sessions/recording.py),
FP_SEARCH (the person search's address, like http://127.0.0.1:8766: turns GET /search/people/... on).

Faces:
  fastpipe keeps the faces it was given by enroll in GPU memory and loses them when it exits. With
  FP_DB=<PostgreSQL address> and FP_FACE_KEY=<a secret> the bridge keeps them (faces.py, which needs psycopg 3):
  every face fastpipe stores is written to the database with its name and the picture it was made from, and every
  stored face is given back to fastpipe each time it starts, so names outlast a restart of the pipeline, of the
  bridge and of the machine. Without FP_DB nothing changes and nothing but the standard library is needed.
Zone names: after each zone list ("Z <cam> ...") the bridge sends one "ZN <cam> <zone id> <Base64 of the name>" for every
  zone that has a name, because fastpipe forgets a camera's zone names whenever it gets that camera's zone list.
Names: a name given to a face is also sent to fastpipe ("N <label> <Base64 of the name>"; "N <label> -" removes it) so that
  it can write the name beside the face in the drawn video. Names are never written to the log.
Files: a clip or an upload is sent to fastpipe as a path ("C <cam> <path>", the rest of the line). The path stays on the
  server: a client only ever sees {"clip": name} or {"upload": id}, and the path is blanked out of any line fastpipe
  prints. Clips and uploads are for a client's own session: the FP_CAMERAS file and camera_add take rtsp:// cameras only.
The bridge has no login: whoever can reach the port can run the pipeline and read the probes.
A camera address can carry a password: it goes to fastpipe and nowhere else, not to the log and not to a client.
The code is in bridge_parts/ beside this file; its __init__.py says which file holds what.
"""
import os
import sys
import threading
from http.server import ThreadingHTTPServer

from bridge_parts.cameras.files import reset_uploads
from bridge_parts.cameras.listfile import load_cameras
from bridge_parts.core import state
from bridge_parts.core.config import (CAMERAS_EDIT, CAMERAS_FILE, FACE_KEY, FACES_DB, FASTPIPE, HOST, MODEL, PORT,
                                      SELFCHECK, STANDING)
from bridge_parts.core.log import log
from bridge_parts.core.state import current, hub
from bridge_parts.health.selfcheck import run_selfcheck
from bridge_parts.sessions.control import stop_session
from bridge_parts.sessions.recording import start_recording
from bridge_parts.standing.run import run_standing, standing_session
from bridge_parts.web.handler import Handler


def main():
    cameras = load_cameras(CAMERAS_FILE) if STANDING else None      # a list that cannot be used ends the bridge here
    reset_uploads()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    log(f"bridge listening on http://{HOST}:{PORT}  (fastpipe: {FASTPIPE})")
    if HOST not in ("127.0.0.1", "localhost"):
        log("the bridge has no login: whoever can reach this port can run the pipeline")
    if SELFCHECK:
        threading.Thread(target=run_selfcheck, daemon=True).start()
    if FACES_DB:
        try:
            from faces import Faces     # needs psycopg; only imported when the faces are kept
        except ImportError as e:
            sys.exit(f"FP_DB is set, and the Python package psycopg (version 3) is missing: {e}")

        def faces_loaded():             # the database answered after fastpipe was ready: give it the faces now
            with hub:
                s = current()
                if s is not None and s.alive and s.ready and not s.gone:
                    s.load_faces()
        state.faces = Faces(FACES_DB, FACE_KEY, MODEL, log, faces_loaded)
        log(f"faces are kept in PostgreSQL for the recogniser {MODEL}" if FACE_KEY else
            "FP_DB is set and FP_FACE_KEY is not: faces are not kept")
    start_recording()           # FP_RECORD_DB: the recorder, in a thread of the bridge. Nothing when it is not set
    if STANDING:
        # the standing session exists from here on, so a client always finds one; run_standing starts fastpipe
        state.session = s = standing_session(cameras)
        log(f"standing session: {len(cameras)} cameras ({', '.join(s.ids)}) from {CAMERAS_FILE}"
            + (". Clients may change the list (FP_CAMERAS_EDIT)" if CAMERAS_EDIT else ""))
        if CAMERAS_EDIT and HOST not in ("127.0.0.1", "localhost"):
            log("whoever can reach this port can add and remove cameras")
        threading.Thread(target=run_standing, daemon=True).start()
    if os.environ.get("FP_WATCH_STDIN"):
        # started over ssh: when the connection goes away (stdin closes), stop the pipeline and exit
        def watch():
            try:
                while sys.stdin.buffer.read(4096):
                    pass
            except OSError:
                pass
            log("launcher went away, stopping")
            stop_session()
            os._exit(0)
        threading.Thread(target=watch, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_session()


if __name__ == "__main__":
    main()
