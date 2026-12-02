# Service API

The service takes live video from up to 16 cameras and returns, for every frame, the faces it sees: a box, a track
ID, a name and a zone for each. It also keeps a per-second summary of who is in each camera and zone. This page says
what each endpoint does and what the data looks like.

A camera is either an **IP camera** the service reads itself over RTSP, or video a client **pushes** over the
WebSocket. Both kinds can be in the same session.

The service is `bridge.py` (this folder) with the `fastpipe` pipeline behind it. It listens on port 8765.

## Endpoints at a glance

| Endpoint | Type | What it does | What comes back |
|---|---|---|---|
| `/ws` | WebSocket | The main one. Video and commands go in, results come out | One JSON message per frame, plus events |
| `/presence` | GET | Who is in each camera and zone, second by second | JSON list, one record per camera and zone per second |
| `/` | GET | The camera test page | HTML |
| `/clips` | GET | Lists the test clips stored on the GPU machine | JSON list of file names |
| `/clip/<name>` | GET | Sends one test clip | MP4 video |
| `/healthz` | GET | Health probe: is the service process alive | Always 200 while it can answer |
| `/readyz` | GET | Health probe: can the service do its job right now | 200 or 503, with the reason in JSON |

## How a session goes

1. Open the WebSocket at `ws://<host>:8765/ws`.
2. Send `start` with the cameras: IP camera addresses, or a number of cameras you will push video for.
3. Wait for the `ready` event (about 6 seconds: the models load).
4. For pushed cameras, send video frames. At any time, also send `zones`, `enroll` or `camera`.
5. Receive one result message per frame of every camera, and read `GET /presence` for the per-second summary.
6. Send `stop`, or just close the connection.

One session runs at a time, because there is one GPU. A new `start` from anyone stops the session before it.
**The session lives as long as the WebSocket that started it**, IP cameras included: when that client disconnects,
the cameras stop being read.

## The output: one result per frame

Every frame of every camera comes back as one line of JSON:

```json
{"cam":0,"seq":123,"ms":21.4,"det":1,"b":[[412.0,188.5,470.0,262.0,7,1,2,3],[905.5,301.0,948.0,355.5,9,1,-1,0]]}
```

Read it as: camera 0, frame 123, took 21.4 ms, the detector ran on this frame, and it shows two faces.

| Field | Type | Meaning |
|---|---|---|
| `cam` | integer | Which camera, counting from 0 |
| `seq` | integer | The frame number. Pushed camera: the number you attached to the frame, so you can pair the result with it. IP camera: a count the service keeps, starting at 0 and carrying on across reconnects |
| `ms` | number | Milliseconds from the frame arriving at the service to this result being ready |
| `det` | 0 or 1 | 1: the detector looked at this frame. 0: the boxes were filled in by the tracker from the frames around it |
| `b` | list | One entry per face. Empty (`[]`) when there are no faces |

Each face in `b` is a list of 8 numbers, always in this order:

| Position | Name | Meaning |
|---|---|---|
| 0, 1 | `x1`, `y1` | Top-left corner of the face box, in pixels of that camera's frame (1280x720 for pushed video; an IP camera's own size, given in its `camera` event) |
| 2, 3 | `x2`, `y2` | Bottom-right corner of the face box |
| 4 | `track` | Track ID. The same person keeps the same number while they stay in view on that camera. Starts at 1 |
| 5 | `recognised` | 0: the face is new and has not been through recognition yet. 1: it has |
| 6 | `label` | Who it is: the number the face was stored under (see `enroll`). -1 means not known |
| 7 | `zone` | The zone the face is in (see `zones`). 0 means no zone |

So in the example, the first face is track 7, recognised as person 2, standing in zone 3. The second is track 9,
recognised but not a known person, and in no zone.

Things worth knowing when you use these numbers:

- **Results come in groups.** The detector runs 10 times a second: on every third frame at 30 fps. Its result
  arrives together with the filled-in frames before it, in frame order.
- **Track IDs are per camera.** Track 7 on camera 0 and track 7 on camera 1 are different tracks. A person who leaves
  and comes back gets a new ID.
- **A name can come and go.** A known face is re-checked about once a second. If a re-check does not match, `label`
  goes back to -1 until a later one matches.
- **Results carry numbers, not names.** `label` 2 is whatever you decided person 2 is. `GET /presence` reports the
  name you gave with `enroll`.

## Messages you send

Commands are JSON text messages. Video frames are binary messages.

### `start`

```json
{"op":"start","sources":[{"url":"rtsp://user:password@192.168.1.20:554/stream1","id":"gate"},"rtsp://192.168.1.21/live",null]}
```
```json
{"op":"start","cams":2,"zoom":1.0}
```

| Field | Meaning |
|---|---|
| `sources` | One entry per camera, in camera order (camera 0 first). An RTSP address, or `{"url": ..., "id": ...}` to also give the camera the name `GET /presence` reports as `CamID`, or `null` for a camera you push video for (or attach later with `camera`) |
| `cams` | Used when there is no `sources`: the number of cameras, all pushed |
| `zoom` | 0.2 to 1.0, default 1.0. Use 0.5 when faces fill the picture (a webcam at arm's length): the detector misses faces wider than about 400 px, so this shrinks the picture for the detector only |

A session has 1 to 16 cameras (`FP_MAX_CAMS` raises that, up to 64). The number is fixed at `start`: to leave room,
start with extra `null` entries.

The service answers with `ready` when it can take frames. Frames sent before `ready` are dropped. Each IP camera
then gets its own `camera` event when it connects. An address must be `rtsp://` or `rtsps://` with no blanks; a bad
`start` is answered with `error` and no session.

### `camera`

```json
{"op":"camera","cam":2,"url":"rtsp://192.168.1.22/live","id":"lobby"}
```

Attaches an IP camera to a camera slot while the session runs, or swaps the one that is there. `"url": null` detaches
it; the slot then takes pushed video again. The other cameras carry on untouched.

| Field | Meaning |
|---|---|
| `cam` | The camera slot, 0 to one less than the session's camera count |
| `url` | The RTSP address, or `null` to detach |
| `id` | Optional name for `GET /presence` |

The service answers with `camera` events as the camera connects. A bad request is answered with a `camera` event
whose `state` is `rejected`; the session carries on.

**How an IP camera is read:**

- The service takes the camera's own codec (H.264 or H.265), frame size and frame rate. Cameras of different sizes
  can share a session.
- When the stream stops, the service connects again by itself: after 1 second, then 2, 4, 8, and every 10 seconds
  from then on. Each drop and each return is a `camera` event.
- Video is carried over TCP. `FP_RTSP_TRANSPORT=udp` changes that for every camera.
- A camera that states the wrong frame rate is measured for 8 seconds and corrected; a second `online` event follows.

### A video frame (binary)

One message is one frame of one camera: an 8-byte header, then the frame.

| Bytes | Type | Meaning |
|---|---|---|
| 0 | unsigned 8-bit | Camera number |
| 1 | unsigned 8-bit | 1 if this is a key frame, else 0. The service does not use it at present |
| 2-3 | | Zero |
| 4-7 | unsigned 32-bit, little-endian | Frame number. Count 0, 1, 2, ... per camera with no gaps |
| 8 onward | bytes | One H.264 access unit in Annex B form (start codes, not length prefixes) |

The video must be H.264, at up to 30 frames per second, and each camera's stream must begin with a key frame. Send
1280x720: the test page does, and it is the only size tested for pushed video.

### `zones`

```json
{"op":"zones","cam":0,"zones":[{"id":1,"pts":[[0,0],[0.5,0],[0.5,1],[0,1]]},{"id":2,"pts":[[0.5,0],[1,0],[1,1],[0.5,1]]}]}
```

Sets the zones of one camera, replacing the ones it had. Send an empty list to clear them.

| Field | Meaning |
|---|---|
| `cam` | Camera number |
| `id` | The zone's number, 1 to 255. This is what comes back as `zone` |
| `pts` | The corners of the zone, each `[x, y]` as a fraction of the frame: `[0,0]` is top-left, `[1,1]` is bottom-right. At least 3 corners, at most 256 |

A face is in the zone that lies under the **centre of its box**. Where zones overlap, the one later in the list wins.
The service answers with a `zones` event.

### `enroll`

```json
{"op":"enroll","cam":0,"track":7,"label":2,"name":"Asha"}
```

Stores the face of track 7 on camera 0 as person number 2. From then on every face, on every camera, is compared
with it, and results show `label` 2 wherever the comparison matches.

| Field | Meaning |
|---|---|
| `cam`, `track` | The face to store, taken from a result |
| `label` | The number to store it under, 0 to 299 |
| `name` | Optional. The name `GET /presence` lists this person under, up to 60 characters. Without it they are `user_2` |

The service answers with `enrolled`, or with `enroll_failed` if the person left before the face could be taken
(8 seconds). Stored faces last until the session stops.

### `stop`

```json
{"op":"stop"}
```

Stops the session. Closing the WebSocket does the same.

## Messages you receive

Besides results, the service sends events. An event always has an `event` field; a result never does.

| Event | Example | When |
|---|---|---|
| `ready` | `{"event":"ready","cams":2,"w":1280,"h":720,"fps":30,"detect_fps":10}` | The models are loaded: start sending frames |
| `camera` | `{"event":"camera","cam":0,"state":"online","w":1920,"h":1080,"fps":25,"codec":"h264","detail":""}` | An IP camera changed state. `online`: it is delivering video; `w`, `h` are the size its boxes are in. `offline`: `detail` says why and when the next try is. `rejected`: a `camera` command was refused |
| `zones` | `{"event":"zones","cam":0,"count":2}` | A `zones` command was applied; `count` is how many zones the camera now has |
| `enrolled` | `{"event":"enrolled","cam":0,"track":7,"label":2}` | The face was stored |
| `enroll_failed` | `{"event":"enroll_failed","cam":0,"track":7,"label":2}` | The face could not be stored within 8 seconds |
| `log` | `{"event":"log","line":"[engine] ..."}` | A line the pipeline printed. For information only |
| `stopped` | `{"event":"stopped","code":0}` | The session ended. `code` is the pipeline's exit code. `reason` is added when someone else's `start` ended it |
| `error` | `{"event":"error","message":"..."}` | The pipeline could not be started |

## `GET /presence`: who is where, second by second

Returns a JSON list with one record per camera for each finished second, and one per zone when the camera has zones.
Any client can read it while a session runs; it needs no WebSocket.

```
GET /presence?since=1796292942&cam=gate
```
```json
[
  {"CamID": "gate", "ZoneID": "1", "Time_stamp": "2026-12-03T10:15:42Z", "Users": ["Asha"], "Unknown": 1},
  {"CamID": "gate", "ZoneID": "2", "Time_stamp": "2026-12-03T10:15:42Z", "Users": [], "Unknown": 0},
  {"CamID": "gate", "ZoneID": "1", "Time_stamp": "2026-12-03T10:15:43Z", "Users": ["Asha"], "Unknown": 0},
  {"CamID": "gate", "ZoneID": "2", "Time_stamp": "2026-12-03T10:15:43Z", "Users": [], "Unknown": 0}
]
```

| Parameter | Meaning |
|---|---|
| `since` | Unix seconds. Returns the seconds that start at or after it. Left out: only the newest finished second |
| `cam` | Only this `CamID` |
| `zone` | Only this `ZoneID` |

| Field | Type | Meaning |
|---|---|---|
| `CamID` | string | The camera: the `id` given in `start` or `camera`, otherwise the camera number |
| `ZoneID` | string | The zone's number. `"0"` means not in any zone |
| `Time_stamp` | string | Start of the second, UTC, ISO 8601. It is the service's clock when the frame arrived, not the camera's |
| `Users` | list of strings | Names of the known people present, sorted, each once |
| `Unknown` | integer | Faces present that were not recognised |

The rules:

- A second is returned about 2 seconds after it ends, so results that arrive late still count in the right second.
- A face counts as present when it is in at least 2 of the camera's frames in that second.
- A face is put in the zone it was in for most of the second. It is named if it was recognised in at least one
  frame of the second.
- A camera with zones gets one record per zone every second, empty when nobody is there. A `"0"` record is added only
  when somebody is outside every zone. A camera without zones gets one `"0"` record.
- A camera that delivered no frame in a second gets no record for it. So an empty list means no data, and a record
  with empty `Users` and `Unknown` 0 means nobody was there.
- To follow along, ask again with `since` set to the last second you received plus one. The last 600 seconds are
  kept, and a new `start` clears them.
- **Most faces are not recognised in practice**, so expect `Unknown` to carry most of the count. `Unknown` counts
  tracks: one person whose track breaks within a second can count twice.

A `since` that is not a number is answered with HTTP 400.

## The other endpoints

**`GET /clips`** returns the test clips available on the GPU machine:

```json
["cam720_264_rot0.mp4","cam720_265_rot0.mp4","dense45_hevc_rot0.mp4"]
```

**`GET /clip/<name>`** returns one of those files as `video/mp4`. It honours `Range` requests, so a browser can seek
in it.

**`GET /`** returns the test page, which uses everything above.

## Health probes

Two endpoints for whatever keeps the service running (Docker, systemd, a monitor). Neither needs a session.

**`GET /healthz`** answers 200 whenever the service process can answer at all. It looks at nothing else.

```json
{"status": "ok", "uptime_s": 12.3}
```

**`GET /readyz`** answers 200 when every check below passes, and 503 when any one fails. The body is the same shape
in both cases: `ready`, the names of the `failed` checks, and every check with `ok` and a `detail` in words.

```json
{
  "ready": false,
  "failed": ["gpu"],
  "checks": {
    "binary":         {"ok": true,  "detail": "ok", "path": "/opt/fastpipe/build/fastpipe"},
    "libraries":      {"ok": true,  "detail": "every library was found"},
    "det_engine":     {"ok": true,  "detail": "ok", "path": "/opt/fastpipe/engines/det_r384_fp16.plan"},
    "rec_engine":     {"ok": true,  "detail": "ok", "path": "/opt/fastpipe/engines/rec_edgeface_s_fp16.plan"},
    "rec_thresholds": {"ok": true,  "detail": "match_thr 0.58, unknown_thr 0.38", "path": "/opt/fastpipe/engines/rec_edgeface_s_fp16.thr"},
    "gpu":            {"ok": false, "detail": "nvidia-smi not found", "age_s": 0.0},
    "selfcheck":      {"ok": true,  "state": "off", "detail": "not asked for (FP_SELFCHECK=1 turns it on)"},
    "session":        {"ok": true,  "state": "idle", "detail": "no session"}
  }
}
```

| Check | Passes when |
|---|---|
| `binary` | The pipeline program is there and can be run |
| `libraries` | Every library the pipeline program needs is found. Fails when TensorRT is missing |
| `det_engine`, `rec_engine` | The detector and recogniser engine files are there and not empty |
| `rec_thresholds` | The recogniser's threshold file is there and holds both thresholds |
| `gpu` | `nvidia-smi` lists a GPU. One answer is reused for 10 seconds; no answer within 5 seconds fails |
| `selfcheck` | Off unless `FP_SELFCHECK=1`. When on: the engines loaded once at start-up |
| `session` | See the states below |

The `session` check has a `state`:

| State | Meaning | Passes |
|---|---|---|
| `idle` | No session is open | Yes |
| `starting` | The pipeline was started and has not sent `ready` yet | Yes, for 60 seconds |
| `running` | The pipeline is ready. No frames going in is fine | Yes |
| `stalled` | Frames went in for more than 10 seconds and no result came back | No |
| `exited` | The pipeline ended on its own while the session was open | No, until the client stops or leaves |

While a session is open, `session` also carries `cams`, `age_s`, `frames_in`, `results_out`, `last_result_age_s`
and `unanswered_s`, and `exit_code` once the pipeline has exited. `cameras` lists each IP camera with its `id`,
`state`, size and frame rate, without its address.

For IP cameras, `stalled` means: a camera is online and no result came back for 10 seconds. **An offline camera does
not fail the probe.** Restarting the service would not bring a camera back, so watch `cameras` for that instead.

Two things `/readyz` cannot tell apart or see:

- A client that sends video the pipeline cannot decode looks the same as a hung pipeline: both end up `stalled`.
- `gpu` passing means the driver answers. It does not prove that CUDA or video decoding work.

The probes were run on the GPU machine inside the container: both answered as described, `/readyz` went to 503 when
the pipeline was killed during a session and back to 200 when the client left. Their settings, the Docker image that
uses them and the full list of what was tested are in
[`../../fastpipe-deploy/README.md`](../../fastpipe-deploy/README.md).

## When something is wrong

| What you see | Meaning |
|---|---|
| HTTP 400 on `/ws` | The request was not a WebSocket upgrade |
| HTTP 403 on `/ws` | The page that opened the WebSocket was not served by this service |
| HTTP 400 on `/presence` | `since` is not a number |
| HTTP 404 | No such path, or no such clip |
| HTTP 503 on `/readyz` | The service cannot do its job; `failed` names why |
| HTTP 416 on `/clip/<name>` | The byte range asked for is outside the file |
| `stopped` with a `reason` | Another client started a session, which ended yours |
| `stopped` with a non-zero `code` | The pipeline crashed or exited on its own |
| No results after `ready` | Pushed video: check that the stream is H.264 and began with a key frame. IP camera: look at its `camera` events |
| `camera` event `offline`, "cannot connect" | The address, port or password is wrong, or the camera is not reachable from the GPU machine |
| `camera` event `offline`, "no video for 5 s" | The camera accepted the connection and then sent nothing |

## Limits

- One session at a time, 1 to 16 cameras in it (`FP_MAX_CAMS`, at most 64). The session ends when its WebSocket closes.
- Pushed video is 1280x720 H.264, up to 30 frames per second per camera.
- IP cameras: H.264 or H.265 over RTSP, any even frame size from 64 to 8192 pixels a side. Tested with recorded
  clips served over RTSP by `test/rtsp_server.py`, not with a real camera; UDP transport and `rtsps://` were not
  tested.
- On the test machine (RTX 3060 Laptop) 16, 32 and 48 IP cameras at 720p 30 fps kept every frame; 64 lost about a
  fifth. The numbers are in [`README.md`](README.md#ip-cameras-what-was-measured).
- The page shows no picture for an IP camera, only its boxes: the video goes to the service, not to the browser.
- A camera address can carry a password. The service keeps it in memory only and never prints or returns it, but it
  arrives over the WebSocket in the clear.
- Up to 64 faces are detected per frame.
- Up to 300 stored faces (`label` 0 to 299), and they are forgotten when the session stops.
- The service has no login. By default it listens only on the machine's own loopback address, so it is reachable
  only from that machine or through an ssh tunnel (`start.sh` sets one up). `FP_HOST` changes the address; whoever
  can reach the port can run the pipeline.

## Underneath: the pipeline's own interface

`bridge.py` is a thin layer over `fastpipe --live`. If you run the pipeline without the bridge, the same data flows
through three plain channels:

| Channel | Carries |
|---|---|
| One named pipe per camera | Frames in. Each is `FPAU` (4 bytes), the byte count (unsigned 32-bit), the frame number (unsigned 64-bit), then the H.264 access unit. Little-endian |
| Standard output | The result lines and the `ready`, `camera`, `zones`, `enrolled` and `enroll_failed` events, exactly as shown above, one per line |
| Standard input | Commands, one per line: `Z <cam> <zones> {<id> <points> x y x y ...}` sets zones, `E <cam> <track> <label>` stores a face, `C <cam> <rtsp address>` reads that camera from the network (`C <cam> -` goes back to its pipe), `Q` stops |

`test/live_run.py` is a working example of this; it runs pushed and IP cameras together. `GET /presence` is made by
`presence.py` from the result lines, so it exists only with the bridge.
