# Camera service and test page

`bridge.py` is the service in front of the GPU pipeline: it takes video from IP cameras (RTSP) or from a browser,
and returns the faces, track IDs, names and zones for every frame, plus a per-second summary of who was where
(`GET /presence`). `index.html` is a page for trying it: it shows each camera with its boxes and lets you draw zones.
Every endpoint and data format is in [`API.md`](API.md).

## Run it

On the Mac, with the laptop switched on and on the same network:

```bash
./start.sh
```

It copies the page and the bridge to the laptop, starts the bridge inside WSL next to `fastpipe`, tunnels it through
ssh and opens `http://localhost:8765` (use Chrome). Ctrl-C in that terminal stops everything.

`start.sh` needs the GPU machine's address and ssh user: `LAPTOP=<address> LAPTOP_USER=<user> ./start.sh`, or put
those two lines in `live/local.env` once (the file is not in git).

The recogniser is EdgeFace-S. To try another engine: `FP_REC=rec_r50_fp16.plan ./start.sh`. The match threshold
follows the engine.

On the page:

1. **Allow cameras**, then pick a source for Camera 1 and Camera 2: a Mac camera, a video file, a test clip stored
   on the laptop, or **IP camera (RTSP address)**. The service reads an IP camera itself, so the page shows its
   boxes on an empty panel, not its picture. `?cams=8` in the page address gives 8 panels.
2. **Draw zone**: click each corner on the video; double-click, press Enter or click the first corner to finish.
   Zones can be drawn before or while the pipeline runs, renamed and deleted. They are remembered per camera slot.
3. **Start pipeline**. After about 6 seconds boxes appear. Each box shows `#track-id name · zone`.
   **Faces are** (top bar) tells the detector how big faces are. *Auto* picks close-up for a Mac camera and far away
   for a clip or file. The detector misses faces wider than about 400 px of the 720p picture, so close-up shrinks
   the picture by half for the detector only; names are still read from the full picture. Close-up misses small,
   distant faces (15 of 22 found on the CCTV test clip).
4. Click a face to give it a name. The name then shows on both cameras.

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
- The zone of a box is the zone under the **centre of the face box**. It is looked up on the GPU (kernel K7) for
  every delivered box, detected or Kalman-filled. Where zones overlap, the one drawn last wins.
- Faces are detected on 10 of the 30 frames per second; the Kalman filter fills the other 20.
- A name is stored by copying that face's embedding into the gallery on the GPU. Names last until **Stop**.
- An IP camera skips the browser: `fastpipe` connects to it (RTSP over TCP), decodes its own codec, size and frame
  rate on the GPU, and connects again by itself when the stream drops. Cameras of different sizes share a session.
- `presence.py` sums the result lines into one record per camera, zone and second for `GET /presence`:
  `{"CamID":"gate","ZoneID":"1","Time_stamp":"2026-12-02T21:46:50Z","Users":["alice"],"Unknown":14}`.

## Result line

```json
{"cam":0,"seq":123,"ms":21.4,"det":1,"b":[[x1,y1,x2,y2,track,recognised,label,zone], ...]}
```

`ms` is time inside the pipeline (frame arrived to result ready). `det` is 1 for a detected frame, 0 for a filled one.
`recognised` is 0 until the face has been through recognition; `label` is -1 for unknown; `zone` is 0 for no zone.

## Files

| File | Runs on | Purpose |
|---|---|---|
| `start.sh` | Mac | Copy, start and tunnel |
| `index.html` | browser | The page |
| `bridge.py` | laptop (WSL) | The service: WebSocket, camera pipes, IP camera commands, `/presence`, health probes; Python standard library only |
| `presence.py` | laptop (WSL) | Who was in each camera and zone, second by second; used by `bridge.py` |
| `API.md` | | What each endpoint does and what its data looks like |
| `wsl_run.sh` | laptop (WSL) | Stops an old session, starts the bridge |
| `test/test_client.mjs` | Mac | Check without a browser or a camera |
| `test/livefeed.py` | laptop (WSL) | Feed a file straight into `fastpipe --live` and print what comes back |
| `test/rtsp_server.py` | laptop (WSL) | Stand-in IP cameras: serves H.264 and H.265 files over RTSP; can drop, go silent or state a wrong frame rate |
| `test/live_run.py` | laptop (WSL) | Runs `fastpipe --live` on a mix of pushed and IP cameras, checks zones, compares two runs box by box |
| `test/rtsp_session.py` | laptop (WSL) | Runs one session of IP cameras through the service and prints its events, `/readyz` and `/presence` |
| `test/test_presence.py` | anywhere | Unit tests of `presence.py` (`python3 test/test_presence.py`) |
| `local.env` | Mac | Your `LAPTOP` and `LAPTOP_USER` (not in git) |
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
| `libraries` | Every shared library `FP_BIN` needs is found (`ldd`). A good answer is reused for 5 minutes, a bad one for 10 seconds. Fails when TensorRT is neither in the image nor mounted | |
| `det_engine` | `FP_ENGINES/det_r384_fp16.plan` is a readable file that is not empty | `path` |
| `rec_engine` | `FP_ENGINES/FP_REC` is a readable file that is not empty | `path` |
| `rec_thresholds` | The `.thr` file beside the recogniser engine holds `match_thr` and `unknown_thr`. Without it `fastpipe` would use ArcFace R50's thresholds without saying so | `path` |
| `gpu` | `nvidia-smi` lists a GPU. One answer is reused for `FP_GPU_CACHE_S` seconds. No answer within `FP_GPU_TIMEOUT_S` seconds fails | `age_s`: how old the answer is |
| `selfcheck` | The start-up self-check is off (`state` `off`) or has passed (`passed`). It fails while it runs (`running`) and, if it failed (`failed`), until the bridge restarts | `state` |
| `session` | See the states below | `state`, and when a session is open: `cams`, `age_s`, `frames_in`, `results_out`, `last_result_age_s`, `unanswered_s`, `cameras`, and `exit_code` in state `exited` |

The `session` check, by `state`:

| `state` | Meaning | Result |
|---|---|---|
| `idle` | No session is open | passes |
| `starting` | `fastpipe` runs but has not sent `ready` | passes for `FP_START_GRACE_S` seconds, then fails |
| `running` | `fastpipe` has sent `ready`. Frames may or may not be going in | passes |
| `stalled` | Frames kept going in for more than `FP_STALL_S` seconds, counted from the first frame that no result followed. A gap of more than 2 seconds between frames starts the count again. With IP cameras: a camera is online and no result came back for `FP_STALL_S` seconds | fails |
| `exited` | `fastpipe` ended on its own while the session was open. `exit_code` is its exit code, negative for a signal | fails until the session is closed: the page sends `stop` or `start`, or disconnects |

`cams` is the number of cameras, `age_s` the seconds since `start`, `frames_in` the frames handed to `fastpipe`,
`results_out` the result lines it returned, `last_result_age_s` the seconds since the last result (`null` before the
first), `unanswered_s` the seconds frames have been going in without a result. `cameras` lists each IP camera with
its `id`, `state` (`connecting`, `online`, `offline`), size, frame rate and codec, never its address. **An offline
camera does not fail the probe**: restarting the service would not bring a camera back.

What `/readyz` does not show:

- That CUDA, TensorRT and NVDEC work. `nvidia-smi` shows that the driver answers, nothing more.
- That the engine files still fit the GPU and the TensorRT version. `FP_SELFCHECK=1` does: when the bridge starts it
  runs `fastpipe --live` once with a camera pipe nobody writes to, waits up to `FP_SELFCHECK_TIMEOUT_S` seconds for
  `ready`, then stops it. A `start` that arrives meanwhile waits for it. This was run against a stand-in for
  `fastpipe` only, never on a GPU.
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
| `FP_CLIPS` | `/mnt/e/bench` | Folder with the test clips the page lists |
| `FP_PIPES` | `/tmp/fplive` | Folder for the camera pipes |
| `FP_MAX_CAMS` | `16` | Most cameras one session may ask for, at most 64 |
| `FP_RTSP_TRANSPORT` | `tcp` | Read by `fastpipe`: how IP camera video travels. `udp` was not tested |
| `FP_START_GRACE_S` | `60` | Seconds a new session may take to send `ready` before `/readyz` fails |
| `FP_STALL_S` | `10` | Seconds of frames going in without a result before `/readyz` fails |
| `FP_GPU_CACHE_S` | `10` | Seconds one `nvidia-smi` answer is reused |
| `FP_GPU_TIMEOUT_S` | `5` | Seconds to wait for `nvidia-smi` |
| `FP_SELFCHECK` | `0` | `1`: run the start-up self-check |
| `FP_SELFCHECK_TIMEOUT_S` | `120` | Seconds the self-check waits for `ready` |
| `FP_WATCH_STDIN` | unset | Set by `wsl_run.sh`: exit when the ssh connection that started the bridge goes away |

**The bridge has no login.** With `FP_HOST=0.0.0.0`, anyone who can reach the port can run the pipeline and read
the probes. Only pages served by the bridge itself may open the WebSocket (the `Origin` header must match `Host`);
that check does not replace a login. To run the bridge in a container, see
[`../../fastpipe-deploy/`](../../fastpipe-deploy/README.md).

## Debugging

`FP_LIVE_DEBUG=1` in fastpipe's environment prints, every 10th batch, what the detector found and how many boxes were
delivered. Two test helpers are in `test/`: `test_client.mjs` checks the whole path without a browser
(`node test/test_client.mjs clip.h264 12 2`), and `livefeed.py` (run inside WSL) feeds an H.264 file straight into
`fastpipe --live`, with no bridge or browser.

To try IP cameras without a camera, inside WSL:

```bash
python3 test/rtsp_server.py cam720=/mnt/e/bench/data/cam720.h264 &          # rtsp://127.0.0.1:8554/<any name>
python3 test/rtsp_session.py --zones gate=rtsp://127.0.0.1:8554/a lobby=rtsp://127.0.0.1:8554/b
```

## Limits

- Tested with recorded clips: sent through the page and `test_client.mjs`, and served over RTSP by
  `test/rtsp_server.py`. **No real camera was tested**, neither a Mac camera end to end nor an IP camera.
- Pushed video needs a browser with WebCodecs H.264 encoding (Chrome on macOS) and is sent as 1280x720 at up to
  30 fps; other shapes are letterboxed. IP cameras keep their own size.
- Up to 16 cameras in one session (`FP_MAX_CAMS`, at most 64); the page shows 2 unless opened with `?cams=N`.
- One session at a time, and it ends when the client that started it disconnects, IP cameras included.

## IP cameras: what was measured

On the test laptop (RTX 3060 Laptop), with `test/rtsp_server.py` serving recorded clips on the same machine:

| Check | Result |
|---|---|
| Same clip pushed and over RTSP | 98.7% of boxes overlap 0.9 or more (two pushed runs: 98.2%) |
| 720p pushed + 720p RTSP + 1080p 25 fps RTSP in one session | Each camera's boxes equal to its run alone; zones right on every box |
| H.265 1080p 30 fps over RTSP | Decoded, 595 of 595 frames in 20 s, zones right on every box |
| Camera closes the stream every 6 s | `offline`, back `online` about 2 s later, frame numbers carry on |
| Camera goes silent, connection stays open | `offline` after 5 s, `online` 1 s after it answers again |
| Camera unreachable | Tried again after 1, 2, 4, 8, then every 10 s; the other cameras are not disturbed |
| Camera states 30 fps, sends 15 | Corrected to 15 after 13 s |
| 16 / 32 / 48 cameras, 720p 30 fps | Every frame kept; GPU 32% / 35% / 59%; slowest camera's 95th-percentile delay 32 / 25 / 237 ms |
| 64 cameras, 720p 30 fps | About 20% of frames lost; GPU 80%. The GPU's video decoder is the limit: it peaked at 99% busy, as it already did at 48 |
| Through the service: 3 and 16 cameras with ids and zones | `/readyz` 200, one `/presence` record per camera, zone and second |
| A named face in `/presence` | Appeared in 1 of the next 15 seconds in one run and 10 in another: the name is lost whenever a re-check fails (see the model results) |
| The same through the container | 3 cameras (one H.265, one attached late) and 16 cameras: same results, container healthy afterwards |
| The page with two IP cameras (720p H.264, 1080p H.265) | Boxes, zones and each camera's size, frame rate and codec shown |

Not tested: a real IP camera, UDP transport, `rtsps://`, a camera that changes its frame size while connected, and
sessions longer than a minute.
- The bridge has no login. By default it listens only on the laptop's loopback address, so it is reachable only
  through the ssh tunnel. `FP_HOST` changes the address (see Settings).
