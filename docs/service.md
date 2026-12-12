# Camera service and test page

`bridge.py` is the service in front of the GPU pipeline: it takes video from IP cameras (RTSP) or from a browser,
and returns the faces, track IDs, names and zones for every frame, plus a per-second summary of who was where
(`GET /presence`). It sends a camera's video back with the boxes, names and zone outlines drawn in the picture
(every kind of camera), it can read a video file on the server or one you upload as a camera, and with a camera list
(`FP_CAMERAS`) it keeps the cameras running with nobody connected. `index.html` is a page for trying it: it shows
each camera with its boxes and lets you draw zones. With a database (`FP_DB`) the faces you name are kept in
PostgreSQL and loaded into the pipeline each time it starts. Every endpoint and data format is in
[api.md](api.md). The service is in `fastpipe/service/`; its start scripts and tests are in `fastpipe-dev/live/`.

Tested with recorded clips only, never with a real camera; what was measured is at the end of this page. The
GPU results for drawn video are in [pipeline.md](pipeline.md).

## Run it

On the Mac, in `fastpipe-dev/live/`, with the laptop switched on and on the same network:

```bash
./start.sh
```

It copies the page and the bridge to the laptop, starts the bridge inside WSL next to `fastpipe`, tunnels it through
ssh and opens `http://localhost:8765` (use Chrome). Ctrl-C in that terminal stops everything.

`start.sh` needs the GPU machine's address and ssh user: `LAPTOP=<address> LAPTOP_USER=<user> ./start.sh`, or put
those two lines in `fastpipe-dev/live/local.env` once (the file is not in git). It logs in with the ssh key
`~/.ssh/id_ed25519` (`LAPTOP_KEY=<file>` names another) and never asks for a password. `PORT=<n>` changes the port
and `NO_OPEN=1` leaves the browser closed. Of the Settings below it passes on only the port, `FP_REC`,
`FP_CAMERAS` and `FP_CAMERAS_EDIT`: to use any other, start `bridge.py` yourself on the GPU machine or use the
container.

**Cameras kept in a file and changed from the page:**

```bash
FP_CAMERAS=/root/fastpipe/cameras.json FP_CAMERAS_EDIT=1 ./start.sh
```

The file is on the GPU machine and need not exist yet. The page then shows a **Cameras** list with a form: type a
name and an `rtsp://` address and click Add camera, or click Remove beside one. The service writes the file and
starts the pipeline again with the new list; at its next start it reads the file and runs those cameras with
nobody connected.

If the Docker container ([docker.md](docker.md)) runs on that machine, stop
it first (`docker stop fastpipe`): both use port 8765, and `wsl_run.sh` stops every `bridge.py` it finds.

The recogniser is EdgeFace-S. To try another engine: `FP_REC=rec_r50_fp16.plan ./start.sh`. The match threshold
follows the engine.

On the page:

1. **Allow cameras**, then pick a source for Camera 1 and Camera 2: a Mac camera, a video file, a test clip stored
   on the laptop, or **IP camera (RTSP address)**. The page asks the service what it can do (`GET /config`). When the
   video mode is `drawn` and the browser has `VideoDecoder`, a test clip is read by the service from its own folder
   and a video file from this computer is uploaded to the service (`POST /upload`) and read there; the page then
   plays the video the service sends back, with the boxes already in it. In `raw` mode, and in a browser without
   `VideoDecoder`, a clip or file is played by the page and its frames are pushed, as before. The service reads an
   IP camera itself in both modes. In `raw` mode its video comes back as the camera encoded it, about a second at a
   time, shown about 1.3 seconds late with each frame's own boxes, drawn by the page; until the first key frame
   arrives, and in a browser that cannot decode the camera's codec, only the boxes are shown.
   `?cams=8` in the page address gives 8 panels (1 to 64).
2. **Draw zone**: click each corner on the video; double-click, press Enter or click the first corner to finish.
   Zones can be drawn before or while the pipeline runs, renamed and deleted. They are remembered per camera slot,
   in that browser.
3. **Start pipeline**. After about 6 seconds boxes appear. Each box shows `#track-id name · zone` (in drawn
   video the pipeline writes `#track name - zone`, ASCII only).
   **Faces are** (top bar) tells the detector how big faces are, for the whole session. *Auto* picks close-up when
   any panel is a Mac camera, and far away otherwise (clips, files, IP cameras). The detector misses faces wider
   than about 400 px of the 720p picture, so close-up shrinks the picture by half for the detector only (*very
   close*: to a third); names are still read from the full picture. Close-up misses small, distant faces (15 of 22
   found on the CCTV test clip).
4. Click a face to give it a name. The name then shows on both cameras.

When the service runs a camera list (`FP_CAMERAS`), the page shows those cameras as soon as it opens: there is
nothing to pick or start. Zones and names set on one page appear on every other page that is open, and the zones
are kept by the service, not by the browser. While you are drawing a zone, the page does not take another page's
zones for that camera; when you finish, your list replaces theirs.

With `FP_CAMERAS_EDIT=1` as well, the page lists the cameras with their state and can add and remove them. A
change stops every camera for about 10 seconds and clears the names given to faces. The page never shows an
address again after it is added.

## How it works

```
Mac browser                              laptop (WSL)                         GPU
camera -> 1280x720 -> H.264 encoder --WebSocket over ssh--> bridge.py --pipe--> fastpipe --live
  keeps each sent frame                                                         NVDEC -> detect -> track -> zone
  draws frame N with result N  <------------- JSON line per frame <------------ -> recognise -> names
```

- Every frame carries a number. The pipeline returns one result line per frame with the same number, so the page
  draws each frame with exactly the boxes computed for it. The video is shown a fraction of a second late (the page
  prints how much) instead of live with trailing boxes.
- A dashboard that only needs video and events can send `{"op":"results","on":false}` on its WebSocket.
  Only that socket stops receiving frame-result JSON. The interactive camera page keeps the default (on) for face
  clicks and overlays. The bridge still processes every result for `/presence` and the optional recorder.
- The zone of a box is the zone under the **centre of the face box**. It is looked up on the GPU (kernel K7) for
  every delivered box, detected or Kalman-filled. Where zones overlap, the one drawn last wins.
- Faces are detected on 10 of the 30 frames per second; the Kalman filter fills the other 20.
- A name is stored by copying that face's embedding into the gallery on the GPU. Names last until **Stop**.
- With `FP_DB` and `FP_FACE_KEY`, `fastpipe` hands the stored embedding and its 112x112 picture to the bridge,
  `faces.py` writes both to PostgreSQL (encrypted, in the recorder's tables), and at every start of `fastpipe` the
  bridge loads each stored face back into the gallery. The `forget` command removes one. Rules:
  [api.md](api.md#faces-kept-in-a-database-fp_db).
- An IP camera skips the browser: `fastpipe` connects to it (RTSP over TCP), decodes its own codec, size and frame
  rate on the GPU, and connects again by itself when the stream drops. Cameras of different sizes share a session.
- **Drawn video** (`FP_VIDEO=drawn`, the default) works for every camera, pushed ones too. For each camera somebody
  watches, `fastpipe` keeps a copy of every decoded frame on the GPU, waits for that frame's result, draws the zone
  outlines, the face boxes and their tags (`#track name - zone`) into the copy, encodes it as H.264 with the GPU's
  encoder, and writes the encoded frames to a file about every 0.2 s, each with the number of its result line. The
  bridge sends each file as one binary message to the clients that asked (`video` command). The page only plays it
  with `VideoDecoder`. If the encoder cannot open, the clients get a `video` event `off` with the reason. Names
  reach the pipeline as `N` lines, zone names as `ZN` lines.
- **Raw video** (`FP_VIDEO=raw`) is for IP cameras only: `fastpipe` writes the camera's own compressed frames to a
  file about once a second, each with the number of its result line, and the bridge sends that file to the
  clients that asked. The page decodes it with `VideoDecoder` and draws the boxes itself. Nothing is re-encoded.
- **A video file as a camera.** A source may be `{"clip": "<name>"}`, a file in the server's clips folder, or
  `{"upload": "<id>"}`, a file a client sent with `POST /upload` (at most 8 stored, each up to `FP_UPLOAD_MAX_MB`).
  The bridge turns the name or id into a real path inside the right folder and gives `fastpipe` `C <cam> <path>`;
  the pipeline plays the file at its own frame rate, starts again at its end, and reports it like an IP camera. The
  path never goes to a client. An upload is deleted when its session ends.
- With `FP_CAMERAS=<file>` the bridge starts the cameras in that file by itself and starts `fastpipe` again when it
  ends (after 2, 4, 8, 16, then every 30 seconds). Clients cannot start, stop or change cameras; they watch, and
  may set zones, name faces and take video.
- With `FP_CAMERAS_EDIT=1` as well, a client may add and remove cameras (`camera_add`, `camera_remove`). The bridge
  checks the new list, writes the file, stops `fastpipe` and starts it with the new list. Zones a client sets are
  written to the file too. The file may be missing or empty at start.
- `presence.py` sums the result lines into one record per camera, zone and second for `GET /presence`:
  `{"CamID":"gate","ZoneID":"1","Time_stamp":"2026-12-02T21:46:50Z","Users":["alice"],"Unknown":14}`.

## Result line

```json
{"cam":0,"seq":123,"ms":21.4,"det":1,"b":[[x1,y1,x2,y2,track,recognised,label,zone,score], ...]}
```

`ms` is time inside the pipeline (frame arrived to result ready). `det` is 1 for a detected frame, 0 for a filled one.
`recognised` is 0 until the face has been through recognition; `label` is -1 for unknown; `zone` is 0 for no zone.

## Add a person in the browser (`/enroll`)

`http://127.0.0.1:8765/enroll` is the camera page with one more panel, "Add a person". Start the pipeline with a
camera, type the employee ID and the name, press Begin, look at the camera and turn your head slowly in a circle. A
ring around the face fills as faces are taken, up to 8.

- The faces are combined into one. The person's gallery row is the mean of the embeddings of all the faces taken,
  brought back to length 1, so the pipeline's one dot product with it compares a face on a camera with the person
  as seen from every side that was taken. One row per person: the limit stays 300 people.
- How: each further face is sent with `"combine": true` under a spare label. The service takes its embedding from
  the pipeline's answer, writes the new mean into the person's row (`G`), empties the spare row, and keeps the mean
  in the database with the first face's picture.
- A further face is taken when the one in view scores under 0.70 against the row and over 0.30: it adds something
  and is still a clear face. The page has no estimate of the head's angle.
- Faces stored for that employee ID before are forgotten first. The name goes to `people.name` (needs `FP_DB` and
  migration 004).
- The single faces are kept only while the session runs. A person cannot be added to later: do it again.
- It needs a session this page started, so it does not work while the service runs a fixed camera list.
- **Tested:** what the page sends and the mean, against the stand-in pipeline and PostgreSQL (`test_faces.py`). On a
  Tesla T4 on 8 December 2026, in Chrome on a Mac with a laptop webcam and ArcFace R50, the panel took 8 faces each
  for two people. The browser tab still ran the page from before `combine` was added, so each face got a row of its
  own. **Not tested:** the combined row from a browser, and whether a combined row raises the match rate on a camera.

## A face from a photo file

`fastpipe/service/enroll_photo.py` stores a person's face from a photo, through the running service. The file's name
without its ending is the employee ID:

```bash
python3 fastpipe/service/enroll_photo.py E1001.jpg E1002.png     # or a folder of .jpg, .jpeg and .png files
```

The pipeline stores a face only from video. So the script makes each photo into a four-second video of that one
picture (it needs the `ffmpeg` program), posts it with `POST /upload` and sends one command, `enroll_photo`, which
names the upload and the person and no camera ([api.md](api.md#enroll_photo)). The service plays the video in a
slot of the pipeline that no client sees and stores the face found there. The face is then kept like any other: in
PostgreSQL when the service runs with `FP_DB` and `FP_FACE_KEY`, otherwise until the pipeline stops.

- A photo is refused when no face is found, when it shows more than one face (`--largest` takes the largest), or
  when the face is already known under another name. A person stored already gets the new face in place of the old.
- `--bridge http://host:port` for a service that is not on `127.0.0.1:8765`.
- A session that is running goes on and gets the face; its cameras are not touched. With none running, the service
  starts the pipeline with no cameras for the photos and stops it when the script ends: once for all the photos of
  one run. Nothing of a photo shows in `GET /presence`.
- It does not work while the service runs a fixed camera list (`FP_CAMERAS`), which takes no files: start the
  service without the list, store the faces, start it with the list again.
- Until 11 December 2026 the script started a session of its own for every photo and sent `enroll` for camera 0.
  That ended whatever session was running, and named a camera that was not one.
- **Tested** on a Mac against the stand-in pipeline (`test_enroll_photo.py`, 9 tests), and on a Tesla T4 on
  11 December 2026: 13.5 s for a photo with no session running, 3.0 s into a running session, whose camera kept
  30 results a second ([api.md](api.md#enroll_photo) has the rest). **Not tested:** the script's command line on
  the real pipeline (its `enroll()` was called there, one photo at a time), a photo that is not a frame of a test
  clip, and `POST /people` since this change.

The same over HTTP, with the person's name: `POST /people` ([api.md](api.md#post-people-a-person-from-a-photo)).

## Files

`bridge.py`, `presence.py`, `faces.py`, `enroll_photo.py` and `index.html` are in `fastpipe/service/` (moved there on 6 December
2026). Each of the four Python files has its parts in a folder beside it (`bridge_parts/`, `presence_parts/`,
`faces_parts/`, `enroll_photo_parts/`; split on 10 December 2026, no file over 200 lines). `bridge_parts/__init__.py`
lists which file holds what. The others are in `fastpipe-dev/live/`:

| File | Runs on | Purpose |
|---|---|---|
| `start.sh` | Mac | Copy, start and tunnel |
| `index.html` | browser | The page. Reads `/config`; plays drawn video; can use a server clip or upload a file; falls back to the older behaviour (boxes drawn by the page) when the service has no `/config` or the browser has no `VideoDecoder` |
| `dashboard/` | browser | The operator dashboard at `/dashboard/`: `app.js` (screens and the socket), `fp-video.js` (plays the service's video), `device-camera.js` (sends this device's camera as a pushed camera). Without a camera list, Configure's **Add a camera** takes an RTSP address, this device's camera or a test clip into a session the page owns (8 slots; it ends when the page closes, nothing is saved); with a list it uses `camera_add` and `camera_remove`. Zones are rectangles drawn on the picture, may not overlap, and can be removed. Register faces takes up to 8 faces of one person with this device's camera, as `/enroll` does. Home has the person search (a name box and a Now-or-day button): it asks `GET /search/people/...`, so it needs `FP_SEARCH`. `index.html`, `astryx.css` and `report-controls.js` there are built by `fastpipe-dev/agent-tools` |
| `bridge.py` | laptop (WSL) | The service: WebSocket, camera pipes, IP camera, clip and upload sources, `POST /upload`, `GET /config`, video pieces (drawn or raw), names for the pipeline, the camera list, `/presence`, health probes, `GET /search/people/...` passed on to the person search (`FP_SEARCH`), the recorder run inside it (`FP_RECORD_DB`); Python standard library only, unless `FP_DB` or `FP_RECORD_DB` is set |
| `presence.py` | laptop (WSL) | Who was in each camera and zone, second by second; used by `bridge.py` |
| `faces.py` | laptop (WSL) | The stored faces in PostgreSQL: loads them, writes new ones, deletes forgotten ones; used by `bridge.py` when `FP_DB` is set; needs `psycopg` 3 |
| `wsl_run.sh` | laptop (WSL) | Stops an old session, starts the bridge |
| `test/test_client.mjs` | Mac | Check without a browser or a camera |
| `test/livefeed.py` | laptop (WSL) | Feed a file straight into `fastpipe --live` and print what comes back |
| `test/rtsp_server.py` | laptop (WSL) | Stand-in IP cameras: serves H.264 and H.265 files over RTSP (TCP, UDP or TLS); can drop the stream, state a wrong frame rate, change frame size, or leave the parameter sets out of the video |
| `test/live_run.py` | laptop (WSL) | Runs `fastpipe --live` on a mix of pushed cameras, IP cameras and video files (`file:/path/clip.mp4`, read by the pipeline at its frame rate, in a loop), checks zones and video pieces, compares two runs box by box. `--video` takes the cameras' own video, `--video-drawn` the video with boxes drawn (pushed cameras too) and prints how late it is, `--video-cams K` asks for the first K cameras only |
| `test/rtsp_session.py` | laptop (WSL) | Runs one session of IP cameras through the service, or attaches to a camera list's session (`--watch`), and prints its events, video pieces, `/readyz` and `/presence` |
| `test/fake_fastpipe.py` | anywhere | A stand-in for `fastpipe --live` with no GPU: same command line, control lines (`C` with a path, `V` 0 to 2, `N`, `ZN`), events and video pieces. Its drawn pieces (`cam<N>.d<k>.fpv`, codec byte 0x81) hold canned frames with no boxes in them. `FAKE_VIDEO_FAIL=<text>` makes it answer `V <cam> 2` with `video_failed` |
| `test/test_bridge.py` | anywhere | Tests of `bridge.py` against that stand-in (`python3 test/test_bridge.py`), including per-viewer frame results |
| `test/test_presence.py` | anywhere | Unit tests of `presence.py` (`python3 test/test_presence.py`) |
| `enroll_photo.py` | anywhere with `ffmpeg` | Stores faces from photo files through the running service; Python standard library only |
| `test/test_enroll_photo.py` | anywhere | Tests of the `enroll_photo` command and of `enroll_photo.py` against the stand-in (9 tests; two need `ffmpeg`) |
| `test/test_faces.py` | anywhere | Tests of the stored faces against the stand-in pipeline (19 tests, about 40 seconds). All but five need `psycopg` and a PostgreSQL at `FP_TEST_DB`, and are skipped without them |
| `test/faces_run.py` | GPU machine | The same on the real pipeline: names a face, reads its row, stops and starts everything, kills `fastpipe`, forgets the face, and reports each step |
| `local.env` | Mac | Your `LAPTOP`, `LAPTOP_USER` and, if needed, `LAPTOP_KEY` (not in git) |
| `screenshot.jpg` | Mac | If present: a picture of the page. Not in git, because it shows faces |
| `laptop_known_hosts` | Mac | Optional, not in git: the GPU machine's ssh host key, so the Mac's own known-hosts file is not touched |

## Health probes

`bridge.py` answers two probes on its port. Both are `GET` and need no login. Neither disturbs a running session.

**`GET /healthz`** is the liveness probe. It answers `200` with `{"status":"ok","uptime_s":12.3}` whenever the bridge
can answer. It looks at nothing else: no file, no GPU.

**`GET /readyz`** is the readiness probe. It answers `200` when every check passes and `503` when one fails. The body
has the same shape both times:

```json
{"ready": false,
 "failed": ["rec_engine"],
 "checks": {
  "binary":         {"ok": true,  "detail": "ok", "path": "/opt/fastpipe/build/fastpipe"},
  "libraries":      {"ok": true,  "detail": "every library was found"},
  "det_engine":     {"ok": true,  "detail": "ok", "path": "/opt/fastpipe/engines/det_r384_fp16.plan"},
  "rec_engine":     {"ok": false, "detail": "missing", "path": "/opt/fastpipe/engines/rec_edgeface_s_fp16.plan"},
  "rec_thresholds": {"ok": true,  "detail": "match_thr 0.58, unknown_thr 0.38", "path": "/opt/fastpipe/engines/rec_edgeface_s_fp16.thr"},
  "gpu":            {"ok": true,  "detail": "<the line nvidia-smi printed: GPU name, memory>", "age_s": 3.2},
  "selfcheck":      {"ok": true,  "state": "off", "detail": "not asked for (FP_SELFCHECK=1 turns it on)"},
  "session":        {"ok": true,  "state": "running", "detail": "results are arriving", "cams": 2, "age_s": 4.3,
                     "frames_in": 224, "results_out": 224, "last_result_age_s": 0.0, "unanswered_s": 0.0,
                     "cameras": [{"cam": 0, "id": "gate", "state": "online", "w": 1280, "h": 720, "fps": 30.0,
                                  "codec": "h264", "detail": ""}]}}}
```

`ready` is true when `failed` is empty. `failed` lists the names of the checks that did not pass. Every check has
`ok` (true or false) and `detail` (a short reason in words).

| Check | Passes when | Other fields |
|---|---|---|
| `binary` | `FP_BIN` is a file the bridge may execute | `path` |
| `libraries` | Every shared library `FP_BIN` needs is found (`ldd`). A good answer is reused for 5 minutes, a bad one for 10 seconds. Fails when TensorRT is neither in the image nor mounted. Passes with "not checked" in `detail` when `FP_BIN` is missing or the system has no `ldd` | |
| `det_engine` | `FP_ENGINES/det_r384_fp16.plan` is a readable file that is not empty | `path` |
| `rec_engine` | `FP_ENGINES/FP_REC` is a readable file that is not empty | `path` |
| `rec_thresholds` | The `.thr` file beside the recogniser engine holds `match_thr` and `unknown_thr`. Without it `fastpipe` would use ArcFace R50's thresholds without saying so | `path` |
| `gpu` | `nvidia-smi` lists a GPU. One answer is reused for `FP_GPU_CACHE_S` seconds. No answer within `FP_GPU_TIMEOUT_S` seconds fails | `age_s`: how old the answer is |
| `selfcheck` | The start-up self-check is off (`state` `off`) or has passed (`passed`). It fails while it runs (`running`) and, if it failed (`failed`), until the bridge restarts | `state` |
| `session` | See the states below | `state`, and when a session is open: `cams`, `age_s`, `frames_in`, `results_out`, `last_result_age_s`, `unanswered_s`, `cameras`, `exit_code` in state `exited`, and with a camera list `standing` and `restarts` |

The `session` check, by `state`:

| `state` | Meaning | Result |
|---|---|---|
| `idle` | No session is open | passes |
| `starting` | `fastpipe` runs but has not sent `ready` | passes for `FP_START_GRACE_S` seconds, then fails |
| `running` | `fastpipe` has sent `ready`. Frames may or may not be going in | passes |
| `stalled` | Frames kept going in for more than `FP_STALL_S` seconds, counted from the first frame that no result followed. A gap of more than 2 seconds between frames starts the count again. With IP cameras: a camera is online and no result came back for `FP_STALL_S` seconds | fails |
| `exited` | `fastpipe` ended on its own while the session was open. `exit_code` is its exit code, negative for a signal | fails until the session is closed: the page sends `stop` or `start`, or disconnects |
| `restarting` | Camera list only: `fastpipe` ended or could not be started, and the wait before the next start is running. `detail` says why and how long. `restarts` counts these | fails until `fastpipe` runs again |

With a camera list the session is `idle` only when the list is empty, which `FP_CAMERAS_EDIT` allows; otherwise it
is `starting` before the first start.

`cams` is the number of cameras, `age_s` the seconds since `start`, `frames_in` the pushed frames handed to
`fastpipe` (it stays 0 with IP cameras only), `results_out` the result lines it returned, `last_result_age_s` the seconds since the last result (`null` before the
first), `unanswered_s` the seconds frames have been going in without a result. `cameras` lists each IP camera with
its `id`, `state` (`connecting` until it first reports, then `online` or `offline`), size, frame rate and codec,
never its address. **An offline
camera does not fail the probe**: restarting the service would not bring a camera back.

What `/readyz` does not show:

- That CUDA, TensorRT and NVDEC work. `nvidia-smi` shows that the driver answers, nothing more.
- That the engine files still fit the GPU and the TensorRT version. `FP_SELFCHECK=1` does: when the bridge starts it
  runs `fastpipe --live` once with a camera pipe nobody writes to, waits up to `FP_SELFCHECK_TIMEOUT_S` seconds for
  `ready`, then stops it. A `start` that arrives meanwhile waits for it. On the GPU machine, in the container, it
  passed in 6 to 12 seconds; its failure was only tried against a stand-in for `fastpipe`.
- A single pushed camera that has stopped while others still return results. (An IP camera that stopped shows as
  `offline` in `cameras`.)

The file checks are read from disk on every request. Only the GPU answer is cached. A hung `nvidia-smi` cannot hang
the probe: the probe gives up after the timeout and answers 503.

## Settings

Environment variables of `bridge.py`:

| Variable | Default | Meaning |
|---|---|---|
| `FP_PORT` | `8765` | Port |
| `FP_HOST` | `127.0.0.1` | IPv4 address to listen on. `0.0.0.0` listens on all interfaces, which a container needs |
| `FP_BIN` | `/root/fastpipe/build/fastpipe` | The pipeline binary |
| `FP_ENGINES` | `/root/fastpipe/engines` | Folder with the engines and `.thr` files |
| `FP_REC` | `rec_edgeface_s_fp16.plan` | Recogniser engine |
| `FP_CLIPS` | `/mnt/e/bench` | Folder with the test clips the page lists. A `clip` source may name any `.mp4` file in it |
| `FP_PIPES` | `/tmp/fplive` | Working folder: the camera pipes, the video pieces on their way to clients (deleted as they are sent; left-over ones, drawn ones too, are removed at every start of the pipeline), the uploads (`uploads/`, emptied when the bridge starts) and the self-check's files |
| `FP_VIDEO` | `drawn` | `drawn`: the pipeline draws boxes, names and zone outlines into the video and encodes it again, for every camera slot. `raw`: the camera's own video, for IP cameras only, and the page draws the boxes. Anything else: the bridge does not start. Clients are told in `ready`, in the `session` event and in `GET /config` |
| `FP_UPLOAD_MAX_MB` | `512` | Largest body `POST /upload` takes. Up to 8 uploads are stored, in `<FP_PIPES>/uploads` |
| `FP_MAX_CAMS` | `16` | Most cameras one session may ask for, 1 to 64. Not a number: the bridge does not start |
| `FP_CAMERAS` | unset | A JSON file with the cameras the service runs by itself: `[{"url": "rtsp://...", "id": "gate", "zones": [...]}]`. Clients then cannot start or stop anything. The file holds camera passwords, so keep it private. The format and the rules are in [api.md](api.md) |
| `FP_CAMERAS_EDIT` | `0` | `1`, with `FP_CAMERAS`: clients may add and remove cameras, and the bridge writes the file (new file: readable by its owner only). The file may then be missing or `[]` at start. Every change starts the pipeline again. There is no login: whoever can reach the port can change the list |
| `FP_DB` | unset | A PostgreSQL address: keep the named faces there and load them at every start of the pipeline. Needs `psycopg` 3 and the recorder's migrations ([recorder.md](recorder.md)) |
| `FP_FACE_KEY` | unset | With `FP_DB`: the secret the faces are encrypted with. Without it nothing is stored or loaded |
| `FP_RECORD_DB` | unset | A PostgreSQL address: the service runs the recorder itself and writes who was where, one row per stay, for as long as it runs. Needs `psycopg` 3 and the recorder's migrations; a login in the role `fp_recorder` is enough ([recorder.md](recorder.md#run-it)). Unset: nothing is written unless `recorder.py` runs as a program of its own |
| `FP_SEARCH` | unset | The address of the person search, like `http://127.0.0.1:8766`: turns `GET /search/people/...` on, which the dashboard's search uses ([recorder.md](recorder.md#person-search)). The service has no login: whoever can reach its port can then ask where a person was |
| `FP_RESTART_OK_S` | `60` | Camera list: after a run that returned results this long, the wait before the next start is 2 seconds again |
| `FP_RTSP_TRANSPORT` | `tcp` | Read by `fastpipe`: how IP camera video travels, for every camera. `udp` was tested on one machine only, where no packet is lost |
| `FP_START_GRACE_S` | `60` | Seconds a new session may take to send `ready` before `/readyz` fails |
| `FP_STALL_S` | `10` | Seconds of frames going in without a result before `/readyz` fails |
| `FP_GPU_CACHE_S` | `10` | Seconds one `nvidia-smi` answer is reused |
| `FP_GPU_TIMEOUT_S` | `5` | Seconds to wait for `nvidia-smi` |
| `FP_SELFCHECK` | `0` | `1` (anything but empty or `0`): run the start-up self-check |
| `FP_SELFCHECK_TIMEOUT_S` | `120` | Seconds the self-check waits for `ready` |
| `FP_WATCH_STDIN` | unset | Set by `wsl_run.sh`: exit when the ssh connection that started the bridge goes away |

Read by `fastpipe`, not by the bridge (set them in the pipeline's environment):

| Variable | Default | Meaning |
|---|---|---|
| `FP_DRAW_PRESET` | `p1` | The GPU encoder's preset for drawn video, `p1` (fastest) to `p7` |
| `FP_DRAW_KBPS` | by picture size | The bit rate of drawn video per camera, in kbit/s. Without it: width x height x frame rate x 0.08 bits a second, held between 0.4 and 16 Mbit/s |

**The bridge has no login.** With `FP_HOST=0.0.0.0`, anyone who can reach the port can run the pipeline and read
the probes. A browser page may open the WebSocket only when the bridge itself served it (the `Origin` header must
match `Host`); a program that sends no `Origin` header is let in, so that check does not replace a login. To run the bridge in a container, see
[docker.md](docker.md).

## Debugging

`FP_LIVE_DEBUG=1` in fastpipe's environment prints, every 10th batch, what the detector found and how many boxes were
delivered. Two test helpers are in `test/`: `test_client.mjs` checks the whole path without a browser
(`node test/test_client.mjs clip.h264 12 2`), and `livefeed.py` (run inside WSL) feeds an H.264 file straight into
`fastpipe --live`, with no bridge or browser.

To try IP cameras without a camera, inside WSL:

```bash
python3 test/rtsp_server.py cam720=/mnt/e/bench/data/cam720.h264 &          # rtsp://127.0.0.1:8554/<any name>
python3 test/rtsp_session.py --zones --video gate=rtsp://127.0.0.1:8554/a lobby=rtsp://127.0.0.1:8554/b
```

To try the service and the page with no GPU at all, on any machine: make `FP_BIN` a script that runs
`test/fake_fastpipe.py` (`test/test_bridge.py` shows how) and set `FAKE_H264` to a raw H.264 file for real pictures.

## Limits

- Tested with recorded clips: sent through the page and `test_client.mjs`, and served over RTSP by
  `test/rtsp_server.py`. **No real camera was tested**, neither a Mac camera end to end nor an IP camera.
- Pushed video needs a browser with WebCodecs H.264 encoding (Chrome on macOS) and is sent as 1280x720 at up to
  30 fps; other shapes are letterboxed. IP cameras keep their own size.
- Up to 16 cameras in one session (`FP_MAX_CAMS`, at most 64); the page shows 2 unless opened with `?cams=N`.
- One session at a time. A session a client starts ends when that client disconnects, IP cameras included; a camera
  list (`FP_CAMERAS`) keeps running.
- Video comes back for every camera slot with the boxes drawn in (`FP_VIDEO=drawn`), as H.264 from the GPU's
  encoder: one encoder session for each camera somebody watches. With `FP_VIDEO=raw`, for IP cameras only, as the
  camera encoded it. Either way the page needs a browser with `VideoDecoder`; it was tried in Chromium on a Mac only.
  GPU results for drawn video are in [pipeline.md](pipeline.md).
- Names and zone names in drawn video are ASCII; other characters become `?`. Zones are outlined, not filled.
- Clips and uploaded files are for a client's own session, not for `FP_CAMERAS`. At most 8 uploads are stored, each
  up to `FP_UPLOAD_MAX_MB`; they last until the session that plays them ends. There is no login on `POST /upload`.
- A clip or an upload is played in a loop at the frame rate it states; the container formats were not all tried.
- Names do not survive a restart of the pipeline, unless `FP_DB` is set. Zones set by a client do not survive a restart of the service,
  except with `FP_CAMERAS_EDIT`, which writes them to the camera list.
- Adding or removing a camera (`FP_CAMERAS_EDIT`) starts the pipeline again: every camera stops for about 10
  seconds and names are lost (with `FP_DB` they are loaded again). A camera cannot be changed in place: remove it and add it again.
- The bridge has no login. By default it listens only on the laptop's loopback address, so it is reachable only
  through the ssh tunnel. `FP_HOST` changes the address (see Settings).

## IP cameras: what was measured

On the test laptop (RTX 3060 Laptop), with `test/rtsp_server.py` serving recorded clips on the same machine:

| Check | Result |
|---|---|
| Same clip pushed and over RTSP | 98.7% of boxes overlap 0.9 or more (two pushed runs: 98.2%) |
| 720p pushed + 720p RTSP + 1080p 25 fps RTSP in one session | Each camera's boxes equal to its run alone; zones right on every box |
| H.265 1080p 30 fps over RTSP | Decoded, 595 of 595 frames in 20 s, zones right on every box |
| Camera closes the stream every 6 s | `offline`, back `online` about 2 s later, frame numbers carry on |
| Camera goes silent, connection stays open (the stand-in's process was paused) | `offline` after 5 s, `online` 1 s after it answers again |
| Camera unreachable | Tried again after 1, 2, 4, 8, then every 10 s; the other cameras are not disturbed |
| Camera states 30 fps, sends 15 | Corrected to 15 after 19 s (two 8 s measurements have to agree) |
| 16 / 32 / 48 cameras, 720p 30 fps | Every frame kept; GPU 32% / 35% / 59%; slowest camera's 95th-percentile delay 32 / 25 / 237 ms |
| 64 cameras, 720p 30 fps | About 20% of frames lost; GPU 80%. The GPU's video decoder is the limit: it peaked at 99% busy, as it already did at 48 |
| Through the service: 3 and 16 cameras with ids and zones | `/readyz` 200, one `/presence` record per camera, zone and second |
| A named face in `/presence` | Appeared in 1 of the next 15 seconds in one run and 10 in another: the name is lost whenever a re-check fails (see the model results) |
| The same through the container | 3 cameras (one H.265, one attached late) and 16 cameras: same results, container healthy afterwards |
| The page with two IP cameras (720p H.264, 1080p H.265) | Boxes, zones and each camera's size, frame rate and codec shown |
| RTP over UDP (`FP_RTSP_TRANSPORT=udp`), H.264 and H.265 | Decoded, zones right on every box. Camera and service were on one machine, so no packet was lost |
| `rtsps://` with a self-signed certificate, 70 s | 2,092 frames, zones right on all 45,184 boxes, stopped in 2.6 s. The certificate is not checked. FFmpeg printed one "Error decoding the received TLS packet" line; nothing was lost |
| Camera changes frame size while connected (720p to 1080p, and back) | A second `online` event with the new size; zones right on all 14,254 and 14,141 boxes |
| Video back, pipeline alone: H.264 720p, H.265 1080p, H.264 1080p with B-frames | A piece every 1.00 to 1.03 s; every frame carried the number of a result; FFmpeg decoded every frame of the pieces put back to back |
| The same for a camera that keeps its parameter sets out of the video, and one that drops every 6 s | 420 of 420 and 511 of 511 frames decoded |
| Video back through the service, three cameras, 25 s | 806, 806 and 677 frames, each with the number of a result line the client had received; pieces 1.00 s apart; 2.8, 3.4 and 4.4 Mbit/s |
| 16 cameras for 12 minutes, zones and video on (pipeline alone) | 21,595 frames per camera, none without a result; 95th-percentile delay of the slowest camera 27 ms; process memory flat at 2.1 GB; GPU memory 1,633 MiB at the start and 1,701 MiB at the end, see below |
| Camera list (`FP_CAMERAS`), three cameras, nobody connected | `/readyz` 200 and `/presence` filling after 14 s. A viewer then got results and video and named a face; a second viewer's `session` event listed the name; `start` was refused |
| Pipeline killed (`kill -9`) under a camera list | `/readyz` 503 `restarting` one second later; running with all three cameras online within 15 s; zones kept, names cleared, `/presence` carried on |
| Through the rebuilt container: three cameras with video, zones and a name | 806, 806 and 677 frames of video, each with the number of a result line the client had received; the name in 7 `/presence` records |
| 32 / 48 cameras through the container, 30 s | 29.8 results a second on every camera; GPU 40% / 80%, video decoder 55% / 95% |
| Camera list of 16 cameras in the container for 15 minutes, one viewer taking all 16 videos | 30.0 results a second on every camera; 908 pieces and 27,065 frames of video per camera, every frame numbered, none malformed; `/presence` held its 600 seconds. Memory: see below |
| The pipeline killed inside that container | `restarting` one second later, all 16 cameras online again within 20 s; Docker kept calling the container `healthy` |
| Camera list changed by a client (`FP_CAMERAS_EDIT`), the file missing at start: three cameras added one by one (H.264 720p, H.265 1080p, H.264 1080p), zones set, the first removed | Each change was saved within 0.1 to 2.2 s; every camera gave results again 8.4 to 9.5 s after it. A second camera with a used id was refused. Zones moved with their camera to its new place and were in the file; video came 1.0 s after it was asked for; `/presence` kept the removed camera's records. The file was readable by its owner only, and no address was in the log |
| The service started again on the file it wrote, nobody connected | Both cameras online and `/presence` filling 15 s later |
| Video with the boxes drawn, on a Tesla T4 (7 December 2026, pipeline alone, 8 to 32 cameras) | Every camera kept 29.9 results a second with all 32 watched; the encoder was 77% busy; a drawn frame was 0.26 s old when its piece was read, against 1.0 s for the camera's own video. Through the bridge: three cameras (IP camera, clip, upload), every video frame numbered, names and zone names in the picture. The table is in [pipeline.md](pipeline.md#video-with-the-boxes-drawn-before-and-after) |
| 48 cameras started at once: the frame rate each is announced with | First container run: 8 of the 48 were "corrected" to a wrong rate (38 instead of 30), because frames were still arriving in a backlog while the rate was measured. After the change (a second measurement has to agree): all 48 announced once at 30 fps, pipeline alone and through the container (29.9 results a second each, GPU 76%, video decoder 90%) |
| Faces kept in PostgreSQL (`FP_DB`), on a Tesla T4 in the cloud, one stand-in camera, `test/faces_run.py`, 6 December 2026 | A named face was stored with its 112x112 picture, both encrypted (1,092 bytes for the 1,024-byte embedding; opened with the key it had length 1.0000). Service and pipeline stopped and started: the person was named again with the camera's first result, nobody having named them. `fastpipe` killed: the same. `forget`: no result carried the label in the next 6 s and the row was gone. Neither the key nor an embedding was in the service's log |
| The recorder beside it, on the same database | 4 stays of the named person on the camera, joined to the person row the service had made |

**Memory over time.** In the 15-minute container run the pipeline stayed at 2,216 MB and the service at 27 to 28 MB
and 25 threads, and the GPU read 1,698 MiB in every one of 29 samples. In the 12-minute run of the pipeline alone
the GPU's memory rose in steps from 1,633 to 1,701 MiB over the first 11 minutes. The pipeline builds a CUDA graph
and a TensorRT context the first time each batch size occurs and keeps them, which fits a rise that stops. No run
longer than 15 minutes was made.

**The page and the real pipeline** (7 December 2026, Chrome on a Mac, a Tesla T4 through an ssh tunnel, the
service started by the image's entry script). An IP camera and a 2560x1440 clip on the service played side by
side with the boxes in the picture, at 30 and 24 pictures a second. A frame was on the screen 0.3 seconds after it
reached the browser (median over 60 seconds; 95% within 0.5 s; no gap between pictures over 0.2 s; the decoder
never restarted). A click on a face opened the name box for the track drawn at that spot, three times of three.
A name given in the page was in the picture 0.8 seconds later; a zone drawn and named in the page was outlined
and named in the picture. An uploaded file played. After 22 seconds in a background tab the picture was live again
about 2.5 seconds after the tab came back. One fault was found and fixed there: the page stayed 0.7 to 0.9 seconds
behind, because it only sped up above 0.6 seconds of waiting video; it now holds about 0.25 seconds.

**The page and the stand-in pipeline** (7 December 2026, Chrome on a Mac, no GPU). Tried: drawn mode with a
webcam, a clip read by the service, an uploaded file, upload errors (415, 413, and the page's own size check), drawn
video refused by the service, `raw` mode, a camera list with a camera added from the page, and a browser with
no `VideoDecoder`. The 66 tests of `test/test_bridge.py` cover the service side against the stand-in (about 90
seconds).

**Not tested:**

- A real IP camera, and a camera over a real network: every camera was a recorded clip served on the same machine,
  so no packet was lost or delayed, over TCP or UDP.
- The page showing `raw` video from the GPU, and H.265 in the page at all. Drawn video from the GPU was played
  in the page with two cameras and one viewer, no more. A Mac camera was not pushed to the GPU service with
  drawn video (only to the stand-in).
- Browsers other than Chromium on a Mac.
- On the GPU, a second restart in a row: the waits of 4 seconds and longer, and the return to 2 seconds after a
  good run, were tried with the stand-in pipeline only (`test/test_bridge.py`).
- Changing the camera list from the page on the GPU. The page's list was tried against the stand-in pipeline on
  a Mac; on the GPU the commands were sent by a script. `FP_CAMERAS_EDIT` was not run in the container, and not
  with two clients changing the list at once on the GPU, nor with more than three cameras.
- A run of hours, and more than one viewer taking video at once on the GPU.
- The page against a service that has no `/config`, a dropped connection or a camera going offline during drawn
  play, and the page's message when an upload ends in a network error.
- Drawn video with more than three cameras through the service. The pipeline alone ran 32:
  see [pipeline.md](pipeline.md#video-with-the-boxes-drawn-before-and-after).
- `start.sh` and `wsl_run.sh` since the service moved to `fastpipe/service/`: they copy to and start from the
  new folder (`E:\bench\fastpipe\service` on the laptop), and the laptop was not reachable to try it. The tests
  and the T4 run were repeated from the new folders.
- Stored faces (`FP_DB`): more than one face, a database on another machine or under TLS, a database that goes
  away while the real pipeline runs (tried with the stand-in pipeline only), the container (its image has no
  `psycopg`), the test laptop's GPU, and the page.
