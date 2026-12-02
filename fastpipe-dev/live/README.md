# Camera zone test page

A web page for trying the GPU pipeline with real cameras. It shows each camera with the boxes, track IDs, names and
zones the pipeline returns, and lets you draw zones on the picture.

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

1. **Allow cameras**, then pick a source for Camera 1 and Camera 2 (a Mac camera, a video file, or a test clip stored
   on the laptop).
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
| `bridge.py` | laptop (WSL) | WebSocket to pipes, and the health probes; Python standard library only |
| `API.md` | | What each endpoint does and what its data looks like |
| `wsl_run.sh` | laptop (WSL) | Stops an old session, starts the bridge |
| `test/test_client.mjs` | Mac | Check without a browser or a camera |
| `test/livefeed.py` | laptop (WSL) | Feed a file straight into `fastpipe --live` and print what comes back |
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
                     "frames_in": 224, "results_out": 224, "last_result_age_s": 0.0, "unanswered_s": 0.0}}}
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
| `session` | See the states below | `state`, and when a session is open: `cams`, `age_s`, `frames_in`, `results_out`, `last_result_age_s`, `unanswered_s`, and `exit_code` in state `exited` |

The `session` check, by `state`:

| `state` | Meaning | Result |
|---|---|---|
| `idle` | No session is open | passes |
| `starting` | `fastpipe` runs but has not sent `ready` | passes for `FP_START_GRACE_S` seconds, then fails |
| `running` | `fastpipe` has sent `ready`. Frames may or may not be going in | passes |
| `stalled` | Frames kept going in for more than `FP_STALL_S` seconds, counted from the first frame that no result followed. A gap of more than 2 seconds between frames starts the count again | fails |
| `exited` | `fastpipe` ended on its own while the session was open. `exit_code` is its exit code, negative for a signal | fails until the session is closed: the page sends `stop` or `start`, or disconnects |

`cams` is the number of cameras, `age_s` the seconds since `start`, `frames_in` the frames handed to `fastpipe`,
`results_out` the result lines it returned, `last_result_age_s` the seconds since the last result (`null` before the
first), `unanswered_s` the seconds frames have been going in without a result.

What `/readyz` does not show:

- That CUDA, TensorRT and NVDEC work. `nvidia-smi` shows that the driver answers, nothing more.
- That the engine files still fit the GPU and the TensorRT version. `FP_SELFCHECK=1` does: when the bridge starts it
  runs `fastpipe --live` once with a camera pipe nobody writes to, waits up to `FP_SELFCHECK_TIMEOUT_S` seconds for
  `ready`, then stops it. A `start` that arrives meanwhile waits for it. This was run against a stand-in for
  `fastpipe` only, never on a GPU.
- A single camera that has stopped while others still return results.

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

## Limits

- Tested with recorded clips sent through the page and through `test_client.mjs`. Real cameras use the same path but
  were not tested here.
- Needs a browser with WebCodecs H.264 encoding (Chrome on macOS).
- All cameras are sent as 1280x720 at up to 30 fps; other shapes are letterboxed.
- Up to 4 cameras in the bridge; the page shows 2.
- The bridge has no login. By default it listens only on the laptop's loopback address, so it is reachable only
  through the ssh tunnel. `FP_HOST` changes the address (see Settings).
