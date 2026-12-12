# Service API

The service takes live video from up to 16 cameras and returns, for every frame, the faces it sees: a box, a track
ID, a name and a zone for each. It also keeps a per-second summary of who is in each camera and zone. This page says
what each endpoint does and what the data looks like.

A camera is an **IP camera** the service reads itself over RTSP, a **video file** the service reads itself (a clip
stored on the server, or a file a client uploaded), or video a client **pushes** over the WebSocket. All kinds can be
in the same session. On request the service sends a camera's video back with the boxes, names and zone outlines
already drawn in the picture (every kind of camera), or, in the older `raw` mode, an IP camera's own video as it came.
Every frame is numbered like its result.

The cameras are either named by the client that starts a session, or listed in a file the service reads when it
starts (`FP_CAMERAS`); it then keeps them running by itself, with or without a client. With `FP_CAMERAS_EDIT` a
client may add cameras to that file and remove them.

The service is `fastpipe/service/bridge.py` with the `fastpipe` pipeline behind it. It listens on port 8765.

## Endpoints at a glance

| Endpoint | Type | What it does | What comes back |
|---|---|---|---|
| `/ws` | WebSocket | The main one. Video and commands go in, results come out | Events, per-frame JSON (on by default), and a camera's video when asked for |
| `/config` | GET | What the page may rely on before it starts a session: video mode, uploads | JSON |
| `/upload` | POST | Stores a video file on the server, so a session can play it as a camera | JSON with the file's id |
| `/people` | POST | Adds a person: employee ID, name and a photo of the face | JSON with the person and the face's label |
| `/presence` | GET | Who is in each camera and zone, second by second | JSON list, one record per camera and zone per second |
| `/search/people/<id or name>` | GET | Where a person is now and where they were, today or on the days asked for. Needs `FP_SEARCH` ([below](#person-search)) | JSON |
| `/` | GET | The camera test page | HTML |
| `/dashboard/` | GET | Operator dashboard (multi-screen UI) | HTML, CSS, JS |
| `/enroll` | GET | The same page with "Add a person": several faces of one person, stored while the head turns ([service.md](service.md#add-a-person-in-the-browser-enroll)) | HTML |
| `/clips` | GET | Lists the test clips stored on the GPU machine | JSON list of file names |
| `/clip/<name>` | GET | Sends one test clip | MP4 video |
| `/healthz` | GET | Health probe: is the service process alive | Always 200 while it can answer |
| `/readyz` | GET | Health probe: can the service do its job right now | 200 or 503, with the reason in JSON |

## Person search

`GET /people/<employee-id-or-name>` is served by the [separate read-only search process](recorder.md#person-search)
at `http://127.0.0.1:8766` by default. A page in a browser cannot reach that, so the camera bridge passes the same
request on when it is started with `FP_SEARCH=http://127.0.0.1:8766`: `GET /search/people/<employee-id-or-name>` on
the bridge gives the search's answer, status and all, and `503` `search_unavailable` when `FP_SEARCH` is not set or
nothing answers there. Percent-encode the ID or name as one path segment,
for example `/people/Alex%20Ng`. An exact, case-sensitive employee ID wins. Otherwise, the service looks for a
case-insensitive substring of the name. It does not pick a person when more than one name matches.

| Query | Meaning |
|---|---|
| none | The stays of today |
| `?day=2026-12-08` | The stays of that day |

Example `200` response:

```json
{
  "person": {"employee_id": "E1001", "name": "Alex Ng"},
  "last_seen": {"cam_id": "north-gate", "zone": "Entrance", "region": 2, "last_seen": "2026-12-07T09:14:30+05:30"},
  "here_now": true,
  "date": "2026-12-07",
  "time_zone": "Asia/Kolkata",
  "stays": [
    {
      "cam_id": "north-gate", "zone": "Entrance", "region": 2,
      "first_seen": "2026-12-07T09:12:04+05:30", "last_seen": "2026-12-07T09:14:30+05:30"
    }
  ],
  "has_more": false
}
```

- `here_now` is true when the person was seen in the last 15 seconds (`FP_SEARCH_NOW_S`): then `last_seen` is where
  the person is. The recorder writes every 5 seconds, so it is a few seconds behind the camera, and stays true for
  15 seconds after the person left. `last_seen` and `here_now` are about now, whatever day was asked for.
- `date` is the day the stays are for. `has_more` is true when there were more than 2000 stays and the list was
  cut.

- `last_seen` describes the latest **recorded** camera and zone, not a guarantee the person is still there.
  It is `null` if the person has never been seen. `zone` is the site's room or area name (`null` if not set);
  `region` is the in-camera zone number (`0` if outside any drawn zone).
- `stays` is sorted by start time. It includes each stay overlapping the day in the database session's time zone
  (set by `TZ_SITE` for the supplied Compose database). A stay spanning midnight keeps its stored timestamps,
  and a stay ending exactly at the day's first midnight does not count. Both the last-seen view and stays include any
  saved recording sightings, as well as live sightings. `stays` is `[]` when nothing overlaps the day.
- `400`: invalid search or non-loopback HTTP host, or a day that is not a date written `YYYY-MM-DD`
  (`invalid_date`). `404`: no person found (`person_not_found`). `409`: name matches
  multiple people (`ambiguous_name`); `matches` contains up to 20 names and employee IDs and `has_more` indicates
  whether the list was capped. Retry with an exact ID. `503`: PostgreSQL could not answer (`database_unavailable`).

## How a session goes

1. Open the WebSocket at `ws://<host>:8765/ws`.
2. Send `start` with the cameras: IP camera addresses, clips or uploaded files, or a number of cameras you will push
   video for.
3. Wait for the `ready` event (about 6 seconds: the models load).
4. For pushed cameras, send video frames. At any time, also send `zones`, `enroll`, `forget`, `camera` or `video`.
5. Receive one result message per frame of every camera, and read `GET /presence` for the per-second summary.
6. Send `stop`, or just close the connection.

One session runs at a time, because there is one GPU. A `start` from anyone ends the session that is running,
whoever started it. **A session started this way lives as long as the WebSocket that started it**, IP cameras
included: when that client disconnects, the cameras stop being read. Only that client gets its results, and only it
can change or `stop` it.

To keep cameras running with nobody connected, give the service a camera list instead: see
[Cameras the service runs by itself](#cameras-the-service-runs-by-itself-fp_cameras).

## The output: one result per frame

Every frame of every camera comes back as one line of JSON:

```json
{"cam":0,"seq":123,"ms":21.4,"det":1,"b":[[412.0,188.5,470.0,262.0,7,1,2,3,0.71],[905.5,301.0,948.0,355.5,9,1,-1,0,0.31]]}
```

Read it as: camera 0, frame 123, took 21.4 ms, the detector ran on this frame, and it shows two faces.

| Field | Type | Meaning |
|---|---|---|
| `cam` | integer | Which camera, counting from 0 |
| `seq` | integer | The frame number. Pushed camera: the number you attached to the frame, so you can pair the result with it. IP camera: a count the service keeps, starting at 0 and carrying on across reconnects; the frames in that camera's video carry the same numbers |
| `ms` | number | Milliseconds from the frame arriving at the service to this result being ready |
| `det` | 0 or 1 | 1: the detector looked at this frame. 0: the boxes were filled in by the tracker from the frames around it |
| `b` | list | One entry per face. Empty (`[]`) when there are no faces |

Each face in `b` is a list of 9 numbers, always in this order:

| Position | Name | Meaning |
|---|---|---|
| 0, 1 | `x1`, `y1` | Top-left corner of the face box, in pixels of that camera's frame (1280x720 for pushed video; an IP camera's own size, given in its `camera` event) |
| 2, 3 | `x2`, `y2` | Bottom-right corner of the face box |
| 4 | `track` | Track ID. The same person keeps the same number while they stay in view on that camera. Starts at 1 |
| 5 | `recognised` | 0: the face is new and has not been through recognition yet. 1: it has |
| 6 | `label` | Who it is: the number the face was stored under (see `enroll`). -1 means not known |
| 7 | `zone` | The zone the face is in (see `zones`). 0 means no zone |
| 8 | `score` | How alike the face and the nearest stored face were at the last recognition: their cosine similarity, 1.00 for the same picture. A face is known when it reaches the recogniser's `match_thr` (0.58 for EdgeFace-S; `GET /readyz` shows it). 0 before the first recognition. Added 8 December 2026: a `fastpipe` built before that sends 8 numbers |

So in the example, the first face is track 7, recognised as person 2 with a score of 0.71, standing in zone 3. The
second is track 9, recognised but not a known person (its nearest stored face scored 0.31), and in no zone.

Things worth knowing when you use these numbers:

- **Results come in groups.** The detector runs 10 times a second: on every third frame at 30 fps. Its result
  arrives together with the filled-in frames before it, in frame order.
- **Under overload a frame can go without a result.** One group holds at most 8 frames of a camera. When the
  service falls further behind than that, or drops frames, those frames get no line and `seq` skips.
- **Track IDs are per camera.** Track 7 on camera 0 and track 7 on camera 1 are different tracks. A person who leaves
  and comes back gets a new ID.
- **A name can come and go.** A known face is re-checked about once a second. If a re-check does not match, `label`
  goes back to -1 until a later one matches.
- **Results carry numbers, not names.** `label` 2 is whatever you decided person 2 is. `GET /presence` reports the
  name you gave with `enroll`.

## Messages you send

Commands are JSON text messages. Video frames are binary messages. A command that cannot be carried out is answered
with an `error` event (`camera` and `video` answer with their own event, `state` `rejected`, and `enroll_photo`
with a `photo` event, `state` `refused`); nothing changes and
the connection stays open. A single message may be at most 64 MB; a larger one closes the connection.

### `start`

```json
{"op":"start","sources":[{"url":"rtsp://user:password@192.168.1.20:554/stream1","id":"gate"},"rtsp://192.168.1.21/live",null,{"clip":"door.mp4"},{"upload":"0123456789abcdef0123456789abcdef.mp4","id":"hall"}]}
```
```json
{"op":"start","cams":2,"zoom":1.0}
```

| Field | Meaning |
|---|---|
| `sources` | One entry per camera, in camera order (camera 0 first). A source is `null`, an RTSP address, or an object with an optional `id` and at most one of `url`, `clip`, `upload` (below). `null` is a camera you push video for (or attach later with `camera`). `id` is the name `GET /presence` reports as `CamID`; `{"id": ...}` alone is a pushed camera with a name |
| `cams` | Used when there is no `sources`: the number of cameras, all pushed. With neither, the session has one pushed camera |
| `record` | `false` keeps the session out of `GET /presence`, and its cameras out of `GET /readyz`, so the recorder writes nothing for it. Default: recorded |
| `zoom` | 0.2 to 1.0, default 1.0. Use 0.5 when faces fill the picture (a webcam at arm's length): the detector misses faces wider than about 400 px, so this shrinks the picture for the detector only |

A session has 1 to 16 cameras (`FP_MAX_CAMS` raises that, up to 64). The number is fixed at `start`: to leave room,
start with extra `null` entries. The pipeline is started with one slot more, which no client sees: photos are
played there ([`enroll_photo`](#enroll_photo)).

The service answers with `ready` when it can take frames. Frames sent before `ready` are dropped. Each IP camera
then gets its own `camera` event when it connects.

- `url` is an RTSP address, read over the network by the pipeline.
- `clip` is the name of a video file in the server's clips folder (`FP_CLIPS`), one of the names `GET /clips` lists
  (`{"clip":"door.mp4"}`). The name is letters, digits, `_`, `.` and `-` and ends in `.mp4`. It must be a plain file
  whose real path is inside the folder; a name with a path in it, or a link that points out of the folder, is refused.
- `upload` is an id that `POST /upload` gave (`{"upload":"<32 hex characters>.mp4"}`).
- A clip or an upload is read by the pipeline itself and played at the file's own frame rate; at its end it starts
  again from the beginning. It is reported like an IP camera: it gets `camera` events (`online`, with the file's size,
  frame rate and codec) and shows in `/readyz` under `cameras`. The page sends no video for it, and a pushed frame for
  its slot is ignored. The path on the server never goes to a client: not in an answer, an error or a `camera` event.
- A clip or an upload is for a session a client starts. The `FP_CAMERAS` file and `camera_add` take RTSP cameras
  only and refuse an entry with `clip` or `upload`.
- A source with more than one of `url`, `clip` and `upload`, a name or id that is not as described, or a file that is
  not there is answered with `error`, and nothing changes.
- An address is `rtsp://` or `rtsps://` followed by up to 480 plain (printable ASCII) characters, no blanks. An `id`
  is 1 to 64 plain characters.
- A `start` that breaks one of these rules is answered with `error` and changes nothing: a session that is running
  carries on.
- A `start` that is accepted first ends the session that is running, whoever started it. If the pipeline then
  cannot be launched, `error` follows and no session is left.
- A second `start` from the same client replaces its session; that client gets no `stopped` for the old one.

### `results`

Send `{"op":"results","on":false}` to stop receiving frame-result JSON for **all cameras on this connection**.
The bridge replies `{"event":"results","on":false}`. Results already queued may arrive **before** this reply;
none arrive after it until you send `{"op":"results","on":true}`. Turning them back on resumes live results
without replay. `on` must be a JSON boolean; an invalid value gets an `error` event and changes nothing.

This works before `start`, during a client-owned session, or as a viewer of a standing session. It lasts for
the life of the socket, across session changes. Each new connection starts with results **on**, so existing
clients need no change. A dashboard can send the command as soon as the socket opens. Events, subscribed video,
other viewers, `GET /presence` and the recorder are unaffected. Keep results on for click-to-enroll or raw-video
overlays; they are not needed to play drawn video.

### `camera`

```json
{"op":"camera","cam":2,"url":"rtsp://192.168.1.22/live","id":"lobby"}
```

Attaches an IP camera to a camera slot while the session runs, or swaps the one that is there. `"url": null` detaches
it; the slot then takes pushed video again. The other cameras carry on untouched. Instead of `url` the request may
carry `"clip": "door.mp4"` or `"upload": "<id>"`, to play a file in that slot (same rules as in `start`).

| Field | Meaning |
|---|---|
| `cam` | The camera slot, 0 to one less than the session's camera count |
| `url` | The RTSP address, or `null` to detach |
| `clip`, `upload` | Instead of `url`: a clip or an uploaded file, as in `start`. At most one of the three |
| `id` | Optional name for `GET /presence`. Left out, the slot keeps the name it had |

The service answers with `camera` events as the camera connects; a detach is answered with `offline` and the detail
`detached`. A bad request is answered with a `camera` event whose `state` is `rejected`; the session carries on.
The slot's video subscriptions end when its camera is changed (see `video`). An upload that the slot no longer plays
is deleted.

**How an IP camera is read:**

- The service takes the camera's own codec (H.264 or H.265), frame size and frame rate. Cameras of different sizes
  can share a session.
- When the stream stops, the service connects again by itself: after 1 second, then 2, 4, 8, and every 10 seconds
  from then on. Each drop and each return is a `camera` event.
- A try is given up when the camera does not answer within 10 seconds, or answers and sends no video within 10
  more. A connected camera that sends nothing for 5 seconds is closed and tried again.
- Video is carried over TCP. `FP_RTSP_TRANSPORT=udp` changes that for every camera.
- A camera that states the wrong frame rate is measured and corrected after about 20 seconds, to a whole number;
  a second `online` event follows. A camera that states no usable rate is taken as 25 until then.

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
1280x720: the test page does, and it is the only size tested for pushed video. A frame for a slot that an IP camera
holds (a file counts as a camera here), or for a slot the session does not have, is ignored without an answer.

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
| `name` | Optional, up to 60 characters. The service keeps it with the zone and shows it to other viewers; results and `GET /presence` use the number. In drawn video the name is written beside the zone's outline (without it, `Zone <id>`) |

A face is in the zone that lies under the **centre of its box**. Where zones overlap, the one later in the list wins.
The service answers with a `zones` event; sent before `ready`, the zones are applied and the event sent once the
pipeline is ready.

Some things are tidied without an error, and `count` in the `zones` event says how many zones were kept: a zone with
fewer than 3 corners is left out, corners after the 256th and zones after the 255th are cut, and a coordinate
outside 0 to 1 is moved to the edge.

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
| `name` | Optional. The name `GET /presence` lists this person under, up to 60 characters. Without it they are `user_2`. It is also written beside the face in drawn video |
| `person_name` | Optional, with `FP_DB`: the person's name for `people.name`, up to 200 characters, where `name` is the employee ID |
| `combine` | Optional, `true`: this face joins the other faces sent with `combine` for the same `name` in this session. The first one makes the person's row. Each later one, sent under another free label, is not kept as a row of its own: the person's row becomes the mean of all their embeddings at length 1, the label sent is free again, and `enrolled` carries `into` (the person's row) and `combined` (how many faces are in it) |

Several labels may also carry the same `name` without `combine`: they are then separate faces of one person, and a
face is named after the nearest of them.

The service answers with `enrolled`, or with `enroll_failed` if the person left before the face could be taken
(8 seconds). Stored faces last until the pipeline stops, unless the service keeps them in a database:
see [Faces kept in a database](#faces-kept-in-a-database-fp_db).

### `forget`

```json
{"op":"forget","label":2}
```

Empties person number 2: no face is compared with it any more, its name is dropped, and its row in the database
is deleted if there is one. Every client gets `{"event":"name","label":2,"name":null}`; a label nobody is stored
under gets the same answer. A track that carries the label loses it at its next re-check, within a few seconds;
until then `GET /presence` counts it as a face with no name.

### `enroll_photo`

```json
{"op":"enroll_photo","upload":"0123456789abcdef0123456789abcdef.mp4","name":"E1001","largest":false}
```

Stores a face from a photo. No camera is named: the photo is not a camera of the session.

| Field | Meaning |
|---|---|
| `upload` | The id `POST /upload` gave for a short video of the one picture. The pipeline stores a face only from video; `fastpipe/service/enroll_photo.py` makes the video (four seconds, 1280x720, H.264) and sends this command |
| `name` | The name the face is stored under, up to 60 characters: the employee ID when the service keeps faces in a database |
| `largest` | `true` takes the largest face when the photo shows several. Default `false`: such a photo is refused |

The service plays the upload in a slot of the pipeline that no client sees, the number after the session's last
camera. It looks at the results for two seconds after the first face, then stores that face the way `enroll` does.
The label is the one `name` has already, else the lowest free one. Then the slot is emptied and the upload deleted.

- **Which session.** The one this client started; else the one that is running, whoever started it. Its cameras
  are not touched. With none running, the service starts one with no cameras (not recorded in `GET /presence`),
  which belongs to this client: it ends when the client sends `stop` or disconnects.
- **The answer** is always one `photo` event to the client that asked:
  `{"event":"photo","state":"stored","upload":...,"name":"E1001","label":0}`, or `"state":"refused"` with the
  reason in `detail`: no face, several faces, the face is already stored under another name, the pipeline could
  not store it, another photo is being stored, the session ended, a wrong field. The session's own client also
  gets a `name` event for a stored face.
- One photo at a time. Not with a camera list (`FP_CAMERAS`), which takes no files, and not in a session of 64
  cameras, which has no slot left.
- The photo is looked at with the session's `zoom`.
- **Tested** against the stand-in pipeline (`test_enroll_photo.py`), and on a Tesla T4 on 11 December 2026 with
  EdgeFace-S and no database: with no session running a photo was stored in 13.5 s, the pipeline's start included;
  into a running session of one clip it took 3.0 s, the clip's camera stayed at 30 results a second, and its owner
  saw results for camera 0 only, `"cams":1` in `ready` and a `name` event. The photo was a frame of that clip:
  234 of the camera's next 240 boxes carried the new label. A second face got label 1; the first face under
  another name was refused. **Not tested:** on the real pipeline with `FP_DB`, with more than one camera, with a
  photo that is not a frame of a test clip, and from a browser.

### `video`

```json
{"op":"video","cam":0,"on":true}
```

Asks for a camera's video, or with `"on": false` stops it. What comes back depends on the service's video mode
(`FP_VIDEO`, told to every client in `ready` and in `GET /config`):

- **`drawn`, the default.** The video of **every** camera slot can be had: pushed, IP camera or file. The pipeline
  draws the boxes, names and zone outlines into the picture and encodes it again (H.264, on the GPU). The page only
  plays it.
- **`raw`.** Only an IP camera's own video, not re-encoded, as before. A pushed slot or a slot playing a file is
  `rejected`.

The service always answers:

```json
{"event":"video","cam":0,"state":"on","drawn":true,"detail":""}
```

| Field | Meaning |
|---|---|
| `state` | `on` or `off` as asked, or `rejected` |
| `drawn` | `true` in `drawn` mode, `false` in `raw` mode. The same on every `video` event |
| `detail` | Empty, or why: no session, no such camera slot, a slot that takes pushed video or plays a file (`raw` mode only), or why the pipeline cannot draw this camera (below) |

From then on the camera's video arrives as binary messages until you turn it off, disconnect, or the camera in that
slot is changed (then you get `state` `off` with a `detail`). `on` may be sent before `ready`. In `raw` mode nothing
is sent while the camera is offline.

**If the pipeline cannot make the drawn video of a camera** it prints a `video_failed` event and does not try again
for that camera. The service does not pass that line on. The clients that took that camera's video get
`{"event":"video","cam":k,"state":"off","drawn":true,"detail":"<why>"}`, and a later `on` for the same slot is
`rejected` with the same `detail`, until the camera in that slot is changed or the pipeline is started again. The
reasons the pipeline gives: this build of FFmpeg has no `h264_nvenc` encoder; the GPU's encoder did not open (the
driver's encode library is missing, or the GPU has no encoder session left); the video is not 8-bit 4:2:0; no GPU
memory for the copies of the frames; the encoder refused a frame; the video files could not be written. Paths and
camera addresses are blanked in `detail`, which is cut at 200 characters.

Drawn video costs the GPU one encoder per camera somebody watches. Its numbers are in [pipeline.md](pipeline.md).
`raw` video costs the GPU nothing and takes the camera's own bit rate (the test clips: 2.8 Mbit/s at 720p, 3.4 to
4.4 Mbit/s at 1080p).

### A camera's video (binary, received)

One message holds a piece of one camera's video: about one second in `raw` mode, about 0.2 second in `drawn` mode.
All numbers are little-endian.

| Bytes | Type | Meaning |
|---|---|---|
| 0-3 | text | `FPV1` |
| 4 | unsigned 8-bit | Camera slot |
| 5 | unsigned 8-bit | Codec. Low 7 bits: 1 is H.264, 2 is H.265. **Bit 0x80 set: the boxes are drawn in the picture** |
| 6-7 | unsigned 16-bit | `n`, the number of frames in this message |
| 8-9, 10-11 | unsigned 16-bit | Frame width and height in pixels |
| 12-15 | unsigned 32-bit | Frames per second, times 1000 |
| 16-23 | 64-bit float | When the first frame arrived at the service, in Unix seconds |
| then `n` x 16 bytes | | Per frame: its number (unsigned 64-bit; all ones when the frame has no result), its size in bytes (unsigned 32-bit), 1 if it is a key frame (unsigned 8-bit), 3 zero bytes |
| the rest | bytes | The frames back to back, each one access unit in Annex B form |

How to use it:

- **A frame's number is the `seq` of its result line.** Results arrive first, the video after them, so keep each
  camera's recent results and look them up by number when a frame is decoded (to know which face is under a click,
  for example).
- **Start decoding at a key frame.** A key frame has the stream's parameter sets in front of it, so nothing else is
  needed to set up a decoder.
- Frames are in the order they were encoded. After a camera reconnects, or changes its frame size, wait for the next
  key frame again.
- A message is never more than 240 frames or 6 MB.

**Raw pieces** (codec byte 1 or 2): the camera's own frames, cut after 1 second, earlier before a key frame (not
before half a second). A message starts with a key frame when the camera sent one in time; with a long gap between
key frames the first picture takes that long. With B-frames the numbers are not in rising order.

**Drawn pieces** (codec byte 0x81): the pipeline's own H.264 whatever the camera sends (the low 7 bits are always 1),
no B-frames, one key frame a second. A message holds about 0.2 s of frames and is cut at each key frame. A piece
that does not start with a key frame cannot start a decoder: skip it until one does. Boxes, track numbers, names and
zone outlines are **already in the picture**; draw nothing over them. What is drawn:

- Each zone, **outlined, not filled**, in the colour the page gives that zone number, with the zone's name or, if it
  has none, `Zone N`, at its top-left corner.
- Each face, a box with a tag above it: `#<track> <name>`, and when the face is in a zone, ` - <zone name>`. The name
  is `...` before recognition has looked at the face, `Unknown` when it was looked at and is not a known person, the
  name given with `enroll`, or `Person <label>` when the label has no name. The box and tag are in the zone's colour,
  or white and black outside every zone. A tag is cut at 48 characters.
- The font has ASCII only: every other character of a name is drawn as `?`.
- A frame waits at most half a second for its own boxes; after that it goes out with the newest boxes there are.

`index.html` does all of this with the browser's `VideoDecoder`.

### `stop`

```json
{"op":"stop"}
```

Ends the session this client started. The answer is `{"event":"stopped","code":0}`. Closing the WebSocket does
the same. A client that has no session gets the same answer and nothing else happens: `stop` never ends another
client's session.

## Messages you receive

Besides results, the service sends events. An event always has an `event` field; a result never does.

| Event | Example | When |
|---|---|---|
| `results` | `{"event":"results","on":false}` | Confirms this connection's frame-result setting, only to the client that asked |
| `ready` | `{"event":"ready","cams":2,"w":1280,"h":720,"fps":30,"detect_fps":10,"video":"drawn"}` | The models are loaded: start sending frames. The service adds `video`: `drawn` or `raw`, its video mode |
| `camera` | `{"event":"camera","cam":0,"state":"online","w":1920,"h":1080,"fps":25,"codec":"h264","detail":""}` | An IP camera changed state. `online`: it is delivering video; `w`, `h` are the size its boxes are in. `offline`: `detail` says why and when the next try is, or `detached` after a `camera` command with `"url": null`. `rejected`: a `camera` command was refused |
| `zones` | `{"event":"zones","cam":0,"count":2}` | A `zones` command was applied; `count` is how many zones the camera now has |
| `enrolled` | `{"event":"enrolled","cam":0,"track":7,"label":2}` | The face was stored. The face itself (the pipeline adds it to this line) is never passed on |
| `name` | `{"event":"name","label":2,"name":"Asha"}` | With a database: a stored face was loaded into the pipeline. `"name":null` after `forget`. Also when a face from a photo was stored (`enroll_photo`). With a camera list also after `enroll`: see the next section |
| `photo` | `{"event":"photo","state":"stored","upload":"...","name":"E1001","label":0}` | The answer to `enroll_photo`, only to the client that sent it. `refused` carries `detail` in place of `label` |
| `enroll_failed` | `{"event":"enroll_failed","cam":0,"track":7,"label":2}` | The face could not be stored within 8 seconds |
| `log` | `{"event":"log","line":"[engine] ..."}` | A line the pipeline printed. For information only |
| `stopped` | `{"event":"stopped","code":0}` | The session ended. `code` is the pipeline's exit code, 0 after a `stop`. `reason` is added when another client's `start` ended it. With a camera list: the pipeline ended and is started again in `restart_s` seconds; `reason` says why, and `code` is `null` when the pipeline could not be launched or when a client changed the camera list (`restart_s` is then 0) |
| `video` | `{"event":"video","cam":0,"state":"on","drawn":true,"detail":""}` | The answer to a `video` command; also sent with `off` when the camera in that slot was changed, the camera list was, or the pipeline cannot draw that camera's video |
| `error` | `{"event":"error","message":"..."}` | The message you sent could not be carried out: a `start` that could not start the pipeline, a command with a wrong field, or a message that is not a command. The connection stays open |
| `session`, `zones_set`, `cameras_saved` | | Only with a camera list: see the next section |

## Cameras the service runs by itself (`FP_CAMERAS`)

Set `FP_CAMERAS` to a JSON file and the service starts those cameras when it starts and keeps them running, with or
without a client:

```json
[{"url": "rtsp://user:password@192.168.1.20:554/stream1", "id": "gate",
  "zones": [{"id": 1, "name": "Door", "pts": [[0,0],[0.5,0],[0.5,1],[0,1]]}]},
 {"url": "rtsp://192.168.1.21/live", "id": "lobby"}]
```

`url` is required and is an RTSP address (an entry with `clip` or `upload` is refused); `id` and `zones` are optional
and mean what they mean in `start` and `zones`. The list holds 1 to
`FP_MAX_CAMS` cameras and no `id` twice; a camera without `id` is named by its position (`"0"`, `"1"`, ...), and
that name counts too. A list that cannot be used stops the service at start-up with a message that names the entry
and the reason, never the address. The service reads the file once, when it starts.

What is different from a session a client starts:

- `GET /presence` and `GET /readyz` work from the first second, with no WebSocket open.
- Every WebSocket client is a viewer. Clients come and go without touching the cameras.
- A viewer first gets one `session` event, then session events and (unless disabled with `results`) frame results from every camera:

  ```json
  {"event":"session","standing":true,"editable":false,"video":"drawn","ready":true,"cams":2,
   "cameras":[{"cam":0,"id":"gate","state":"online","w":1280,"h":720,"fps":30.0,"codec":"h264","detail":""},
              {"cam":1,"id":"lobby","state":"offline","w":0,"h":0,"fps":0,"codec":"","detail":"cannot connect: Connection refused; next try in 4 s"}],
   "zones":{"0":[{"id":1,"pts":[[0.0,0.0],[0.5,0.0],[0.5,1.0],[0.0,1.0]],"name":"Door"}]},
   "names":{"2":"Asha"}}
  ```

  `video` is the video mode, as in `ready` (a viewer that connects while the pipeline is starting gets it here, and
  again in `ready`). `ready` is false while the pipeline is starting. `zones` holds the cameras that have zones; `names` the stored
  faces by `label`. No address is in it. A camera that has not reported yet is `connecting`; while the pipeline is
  down every camera is `offline` with the detail `the pipeline is not running`. `editable` says whether clients may
  change the list (below).
- A viewer may send `results`, `zones`, `enroll`, `forget` and `video`. `start`, `stop` and `camera` are answered with `error`, and
  video frames a viewer pushes are ignored. `POST /upload` is answered with 409: there is no session a client could
  play a file in.
- What one viewer sets, all see: a `zones` command is passed on as
  `{"event":"zones_set","cam":0,"zones":[...]}`, and a name that was stored as `{"event":"name","label":2,"name":"Asha"}`.
- **When the pipeline ends, the service starts it again**: after 2 seconds, then 4, 8, 16, and every 30 seconds from
  then on; after a run that returned results for 60 seconds (`FP_RESTART_OK_S`) the wait is 2 seconds again. Viewers
  get `{"event":"stopped","code":-9,"restart_s":2,"reason":"..."}` and a new `session` event, then `ready` and the
  `camera` and `zones` events of the new run. The cameras, the zones as last set and the video subscriptions carry over. Stored
  faces do not, so their names are cleared, unless the service keeps them in a database (`FP_DB`, below): then
  every face is given to the new pipeline, with a `name` event each. Frame numbers and track IDs start again.
- While the pipeline is down, `zones`, `video` and `forget` are taken and applied when it is back; `enroll` is
  answered with `error`.
- Zones set by a client are kept in memory only: after the service itself restarts, the zones are the file's again.
  With `FP_CAMERAS_EDIT` they are written to the file instead.
- The detector setting is the one for far-away faces (`zoom` 1.0).
- While the pipeline waits to be started again, `/readyz` answers 503. A container health check on it turns
  `unhealthy` only if that lasts through three checks in a row (about 90 seconds).

### Changing the list from a client (`FP_CAMERAS_EDIT`)

Set `FP_CAMERAS_EDIT=1` as well and the file becomes the service's to write. The `session` event then says
`"editable": true`, and any client may send:

```json
{"op":"camera_add","url":"rtsp://user:password@192.168.1.22:554/stream1","id":"yard"}
{"op":"camera_remove","cam":0,"id":"gate"}
```

- `camera_add` puts a camera at the end of the list. `id` and `zones` are optional, as in the file. The list takes
  RTSP cameras only: `clip` and `upload` are refused.
- `camera_remove` takes out the camera in slot `cam`. `id` is optional: when it is given and that slot holds another
  camera by now (somebody else changed the list), nothing is removed.
- The service checks the new list as it checks the file at start, writes the file, and **starts the pipeline again**
  with the new list. On the test GPU, with one to three cameras, every camera gave results again 8 to 10 seconds
  after the change.
- The client that asked gets `{"event":"cameras_saved","cams":3}`. Every viewer gets
  `{"event":"stopped","code":null,"restart_s":0,"reason":"..."}` (if cameras were running), a `video` event `off`
  for each video it was taking, and a new `session` event; then `ready` and the cameras' events, as after any start.
- A change that is refused is answered with `error` and changes nothing: a bad address or `id`, an `id` already in
  the list, a full list, or a file that cannot be written.
- The cameras keep their zones. Stored faces go with the pipeline, so their names are cleared (with `FP_DB` they
  are loaded again), and frame numbers and track IDs start again. Video has to be asked for again.
- A slot is a place in the list. Removing a camera moves the ones after it one slot down, and a camera without `id`
  is then reported under its new place. Give every camera an `id`.
- The file may be missing or hold `[]`. The service then runs nothing (`/readyz`: session `idle`, passing) until the
  first `camera_add`. A file it creates is readable by its owner only; an existing file keeps its permissions.
- The `/presence` records that were finished before a change are kept.
- An address is taken and never given back. To change a camera's address, remove the camera and add it again.
- **There is no login**: whoever can reach the port can add and remove cameras. Without `FP_CAMERAS_EDIT`, the
  default, `camera_add` and `camera_remove` are answered with `error`.

## Faces kept in a database (`FP_DB`)

Without this, a stored face is lost when the pipeline stops. With `FP_DB` set to a PostgreSQL address and
`FP_FACE_KEY` to a secret, the service keeps each face in the database the recorder uses
([recorder.md](recorder.md)) and gives every one back to the pipeline each time it starts.

| Setting | Meaning |
|---|---|
| `FP_DB` | The database, for example `postgresql://service:...@127.0.0.1:5432/fastpipe`. Needs the Python package `psycopg` (version 3) and migration `002_faces.sql` (`fastpipe/recorder/migrate.py`). A login in the role `fp_service` is enough |
| `FP_FACE_KEY` | The secret the faces are encrypted with in the database. Without it nothing is stored or loaded. Keep it: a face stored under another key cannot be opened |

- **What is stored:** for each `enroll` that has a `name`, the embedding the pipeline compares with (512 numbers)
  and the 112x112 picture it was made from, both encrypted, in `face_templates`. The name is the person's
  `people.employee_id`; a person not in the table yet is added. A face stored without a name is not kept.
- **One face per `label` and recogniser.** Storing under a label in use replaces the face. Faces of another
  recogniser stay in the table and are not loaded, because embeddings of two models do not compare. Faces of
  people with `active = false` are not loaded.
- **At each start of the pipeline** every stored face is loaded and clients get one `name` event per face. On the
  test GPU a person was named again with the camera's first result.
- **The face never leaves the service:** the `enrolled` event clients get has no embedding and no picture, and
  neither is logged or written to the audit log.
- **When the database is away** the service goes on: faces already loaded stay, new ones wait (up to 1000) and are
  written when it is back. `GET /readyz` reports this under `faces` (below); it does not fail the probe.
- **A wrong key** (it opens none of the stored faces) turns the store off until the service is started with the
  right one: nothing is loaded and nothing is stored.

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
- A face counts as present when it is in at least 2 of the camera's frames in that second (1 is enough when the
  camera delivered only one frame).
- A face is put in the zone it was in for most of the second. It is named if it was recognised in at least one
  frame of the second.
- A camera with zones gets one record per zone every second, empty when nobody is there. A `"0"` record is added only
  when somebody is outside every zone. A camera without zones gets one `"0"` record. A zone that was removed during
  the second still gets its record when somebody was in it.
- A camera that delivered no frame in a second gets no record for it. So an empty list means no data, and a record
  with empty `Users` and `Unknown` 0 means nobody was there.
- To follow along, ask again with `since` set to the last second you received plus one. The last 600 seconds are
  kept, and a new `start` clears them.
- **Most faces are not recognised in practice**, so expect `Unknown` to carry most of the count. `Unknown` counts
  tracks: one person whose track breaks within a second can count twice.

A `since` that is not a number is answered with HTTP 400.

## `POST /upload`: a video file for a session

Stores a video file on the server. The answer is an id to give to `start` or `camera` as `{"upload": id}`; the
pipeline then plays the file as a camera. The body is the raw bytes of the file (not a form).

```
POST /upload
X-FP-Upload: 1
X-FP-Name: lobby.mov
Content-Length: 8421377
```
```json
{"upload":"0123456789abcdef0123456789abcdef.mov","bytes":8421377}
```

| Header | Meaning |
|---|---|
| `X-FP-Upload: 1` | Required. A custom header makes a browser ask first (a CORS preflight), which this server does not answer, so a page from another site cannot post a file through a visitor's browser |
| `Content-Length` | Required. At most `FP_UPLOAD_MAX_MB` megabytes (default 512) |
| `X-FP-Name` | Optional: the file's own name. Only its extension is used: `mp4`, `m4v`, `mov`, `mkv`, `webm`, `ts`, `h264` or `h265`, in any case. Without the header the file is taken as `mp4` |

| Status | Meaning |
|---|---|
| 200 | Stored. The answer is `{"upload": "<32 hex characters>.<extension>", "bytes": n}` |
| 400 | The body is empty, `Content-Length` is not a number, or the body ended before that many bytes (the client went away: nothing is kept) |
| 403 | `X-FP-Upload: 1` is missing |
| 404 | A POST to any other path |
| 409 | The service runs a camera list (`FP_CAMERAS`), which takes no uploads. Or 8 files are stored and the running session plays all of them |
| 411 | No `Content-Length`, or a chunked body |
| 413 | Larger than `FP_UPLOAD_MAX_MB` |
| 415 | `X-FP-Name` is given and its extension is not in the list (a name with no extension counts) |
| 500 | The file could not be written. The reason is in the answer, without a path |

Every answer except 200 is `{"error": "<reason>"}`, and the connection is closed after it. A body that is refused is
not read, so a client that is still sending may see the connection reset instead of the status.

- **At most 8 files are stored.** When a 9th arrives, the oldest one that no session plays is deleted. If the session
  plays all 8, the 9th is refused with 409.
- **An upload is deleted** when the session that plays it ends (stop, disconnect, another `start`), when a `camera`
  command takes it out of its slot, and at every start of the service, which also empties the folder
  (`<FP_PIPES>/uploads`, readable by the service's user only).
- The file is not looked at when it is stored. If the pipeline cannot open or decode it, the slot's `camera` event is
  `offline` with the reason.
- The pipeline opens uploads and clips as plain files only: a file that names another file or a network address
  (a playlist, for example) is not followed.
- **There is no login.** Whoever can reach the port can fill the disk with up to 8 files of `FP_UPLOAD_MAX_MB`.

## `POST /people`: a person from a photo

Adds a person with one request: the employee ID, the name and a photo of the face. The body is the photo file, a
JPEG or a PNG of at most 10 MB that shows one face.

```bash
curl -X POST http://127.0.0.1:8765/people -H 'X-FP-Upload: 1' \
  -H 'X-FP-Employee-Id: E1001' -H 'X-FP-Person-Name: Alex%20Ng' --data-binary @alex.jpg
```

```json
{"employee_id": "E1001", "name": "Alex Ng", "label": 0}
```

| Header | Meaning |
|---|---|
| `X-FP-Upload: 1` | Required, as for `/upload`: another site's page cannot send it |
| `X-FP-Employee-Id` | 1 to 60 characters, percent-encoded UTF-8. It becomes `people.employee_id`, the name `/presence` reports |
| `X-FP-Person-Name` | 1 to 200 characters, percent-encoded UTF-8. It becomes `people.name` |
| `Content-Length` | The photo's size |

`?largest=1` takes the largest face when the photo shows several.

The service makes the photo into a four-second video with the `ffmpeg` program, stores the face the pipeline finds
in it with [`enroll_photo`](#enroll_photo) and then writes the name. No session may be running (409), so the
pipeline is started for the photo and stopped after it: about ten seconds. A person who exists already gets the new
name and the new face. The face is recognised on the cameras from the next session on.

| Status | When |
|---|---|
| 200 | The face is stored and the name is on its way to the database |
| 400 | A header is missing or too long, or the body ended early |
| 403 | No `X-FP-Upload: 1` |
| 409 | The service runs a fixed camera list (`FP_CAMERAS`), or a session is running: stop it first |
| 411, 413, 415 | No `Content-Length`; more than 10 MB; not a JPEG or PNG |
| 422 | The photo is not used; `error` says why: no face, several faces, or the face is already stored under another name |
| 503 | The face store is not ready (`FP_DB`, `FP_FACE_KEY`; see `/readyz`), or `ffmpeg` is not installed |

- It needs migration `004_person_name.sql` (`fastpipe/recorder/migrate.py`). Without it the face is stored and the
  name stays the employee ID; the service's log says that a name was not written.
- The name is written after the answer, in order with the face. If the database goes away in between, it is written
  when it is back.
- The service has no login: whoever can reach the port can add a person.
- **Tested** with the stand-in pipeline and PostgreSQL 17 on a Mac, 8 December 2026. On a Tesla T4 in the cloud the
  same day, with the real pipeline, EdgeFace-S and PostgreSQL 17: a real photo (JPEG) was sent, the answer was 200
  and the face was stored. The person was then named on a laptop webcam only part of the time: about 15 seconds on
  one camera, then Unknown, the score staying near `match_thr`. **Not tested:** the image built from the Dockerfile
  as it is now (the test image was an older image with `ffmpeg`, `psycopg` and these service files added), and
  the session being left out of `GET /presence` on the real pipeline (`"record": false` was added after that run).
  Since 11 December 2026 the face is stored with `enroll_photo`: this endpoint was not run again after that
  change, on the real pipeline or with PostgreSQL (`test_faces.py` needs a database, and none was at hand).

## `GET /config`: what the service can do

Answers 200 with JSON, with no session needed. A page reads it when it loads, to know whether it may send `clip`
and `upload` sources (and so skip sending its own video) and which video mode to expect.

```json
{"video":"drawn","uploads":true,"upload_max_mb":512,"standing":false}
```

| Field | Meaning |
|---|---|
| `video` | `drawn` or `raw`: `FP_VIDEO` |
| `uploads` | `false` when the service runs a camera list (`FP_CAMERAS`), because `POST /upload` is refused then. Otherwise `true` |
| `upload_max_mb` | `FP_UPLOAD_MAX_MB`: the largest file `POST /upload` takes |
| `standing` | `true` when the service runs a camera list |

A service from before this endpoint answers 404; the page then behaves as it always did (boxes drawn by the page, no
uploads).

## The other endpoints

**`GET /clips`** returns the test clips available on the GPU machine (the `.mp4` files in `FP_CLIPS`; these are the
names a `clip` source takes):

```json
["cam720_264_rot0.mp4","cam720_265_rot0.mp4","dense45_hevc_rot0.mp4"]
```

**`GET /clip/<name>`** returns one of those files as `video/mp4`. It honours `Range` requests, so a browser can seek
in it.

**`GET /`** (or `/index.html`) returns the test page, which uses everything above.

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

With `FP_DB`, the body also has `faces`, beside `checks`. It is information and never fails the probe:

```json
"faces": {"state": "ready", "stored": 12, "waiting": 0, "dropped": 0, "detail": ""}
```

`state` is `ready`, `connecting` (no answer from the database yet, or it went away), `no key`, `wrong key`, or
`old tables` (migration 002 has not been run). `stored` counts the faces the pipeline is given, `waiting` the
changes not written yet, `dropped` the changes that were lost (more than 1000 waiting, or refused by the database).

| Check | Passes when |
|---|---|
| `binary` | The pipeline program is there and can be run |
| `libraries` | Every library the pipeline program needs is found. Fails when TensorRT is missing. Where it cannot be checked (the program is missing, or the system has no `ldd`) it passes and `detail` says "not checked" |
| `det_engine`, `rec_engine` | The detector and recogniser engine files are there and not empty |
| `rec_thresholds` | The recogniser's threshold file is there and holds both thresholds |
| `gpu` | `nvidia-smi` lists a GPU. One answer is reused for 10 seconds; no answer within 5 seconds fails |
| `selfcheck` | Off unless `FP_SELFCHECK` is set (to anything but `0`). When on: the engines loaded once at start-up |
| `session` | See the states below |

The `session` check has a `state`:

| State | Meaning | Passes |
|---|---|---|
| `idle` | No session is open | Yes |
| `starting` | The pipeline was started and has not sent `ready` yet | Yes, for 60 seconds |
| `running` | The pipeline is ready. No frames going in is fine | Yes |
| `stalled` | Frames went in for more than 10 seconds and no result came back | No |
| `exited` | The pipeline ended on its own while the session was open | No, until the client stops or leaves |
| `restarting` | Only with a camera list: the pipeline ended or could not be started, and the wait before the next start is running. `detail` says why and how long | No |

While a session is open, `session` also carries `cams`, `age_s`, `frames_in` (pushed frames only), `results_out`,
`last_result_age_s` and `unanswered_s`, and `exit_code` once the pipeline has exited. `cameras` lists each IP camera
with its `cam`, `id`, `state`, size and frame rate, without its address; a camera that has not reported yet is
`connecting` and has only `cam`, `id` and `state`. With a camera list the session is `idle` only while the list is
empty (`FP_CAMERAS_EDIT`), and it adds `"standing": true` and `restarts`, the number of times the pipeline has ended
and been set to start again since the list last changed.

For IP cameras, `stalled` means: a camera is online and no result came back for 10 seconds. **An offline camera does
not fail the probe.** Restarting the service would not bring a camera back, so watch `cameras` for that instead.

Two things `/readyz` cannot tell apart or see:

- A client that sends video the pipeline cannot decode looks the same as a hung pipeline: both end up `stalled`.
- `gpu` passing means the driver answers. It does not prove that CUDA or video decoding work.

The probes were run on the GPU machine inside the container: both answered as described, `/readyz` went to 503 when
the pipeline was killed during a session and back to 200 when the client left. Their settings, the Docker image that
uses them and the full list of what was tested are in
[docker.md](docker.md).

## When something is wrong

| What you see | Meaning |
|---|---|
| HTTP 400 on `/ws` | The request was not a WebSocket upgrade |
| HTTP 403 on `/ws` | The page that opened the WebSocket was not served by this service. A client that sends no `Origin` header, such as a script, is accepted |
| HTTP 400 on `/presence` | `since` is not a number |
| HTTP 403 on `/upload` | The `X-FP-Upload: 1` header is missing |
| HTTP 409, 411, 413, 415 on `/upload` | See [`POST /upload`](#post-upload-a-video-file-for-a-session) |
| HTTP 404 | No such path, or no such clip |
| HTTP 503 on `/readyz` | The service cannot do its job; `failed` names why |
| HTTP 416 on `/clip/<name>` | The byte range asked for is outside the file |
| `stopped` with a `reason` | Another client started a session, which ended yours. With a camera list every `stopped` has one: why the pipeline ended |
| `stopped` with a non-zero `code` | The pipeline crashed or exited on its own |
| `stopped` with `restart_s` | Camera list: the pipeline ended and is started again after that many seconds |
| `error` after a command | The command was refused; `message` says which field is wrong. Nothing changed |
| The connection closes by itself | You did not read fast enough: a client with 64 MB waiting, or more messages than 300 per camera slot of `FP_MAX_CAMS` (4,800 at the default, never fewer than 2,000), is closed, with or without video. The others are not held up. Or you sent a message larger than 64 MB |
| `video` is `on` but no binary message comes | `raw` mode: the camera is offline, it has not sent a full second yet, or its codec is neither H.264 nor H.265. `drawn` mode: the camera sends no frames yet, or the pipeline failed to draw it (a `video` event `off` with a `detail` says so) |
| `video` is `rejected` with the same `detail` as an earlier `off` | The pipeline could not make the drawn video of that camera and does not try again until the camera in the slot is changed |
| No results after `ready` | Pushed video: check that the stream is H.264 and began with a key frame. IP camera: look at its `camera` events |
| `camera` event `offline`, "cannot connect" or "no answer within 10 s" | The address, port or password is wrong, or the camera is not reachable from the GPU machine |
| `camera` event `offline`, "connected, but no video within 10 s" or "no video for 5 s" | The camera accepted the connection and then sent nothing |
| `camera` event `offline`, "the camera closed the stream" or "read failed" | The stream ended; the next try follows by itself |
| `camera` event `offline`, "no video stream this build can decode" or "the GPU decoder does not accept this stream" | The camera's codec or stream format is not one the GPU decoder takes. Set the camera to H.264 or H.265 |

## Limits

- One session at a time, 1 to 16 cameras in it (`FP_MAX_CAMS`, at most 64). A session a client starts ends when
  its WebSocket closes; a camera list keeps running.
- Pushed video is 1280x720 H.264, up to 30 frames per second per camera.
- IP cameras: H.264 or H.265 over RTSP, any even frame size from 64 to 8192 pixels a side. **Tested only with
  recorded clips served over RTSP by `test/rtsp_server.py`, never with a real camera.**
- `rtsps://` encrypts the connection but does not check the camera's certificate, so it does not prove which
  device answered.
- Video comes back with the boxes drawn in it for every camera slot (`FP_VIDEO=drawn`, the default). The pipeline
  encodes it again as H.264, one GPU encoder per camera somebody watches; if the GPU has no encoder left, that camera
  gets a `video` event `off` with the reason. With `FP_VIDEO=raw` it is passed on for IP cameras only, as the camera
  encoded it, and a browser must be able to decode that codec (H.265 is not in every browser).
- Names and zone names in the drawn picture are ASCII: any other character is drawn as `?`. A tag is cut at 48
  characters. Zones are outlined, not filled.
- Video files (clips and uploads) are played in a loop at the frame rate they state. They are not tested for every
  container; an upload the pipeline cannot open shows as an `offline` camera.
- At most 8 uploaded files are stored, each up to `FP_UPLOAD_MAX_MB` (default 512 MB). They last until their
  session ends. Clips and uploads are for a client's own session, not for the camera list.
- On the test machine (RTX 3060 Laptop) 16, 32 and 48 IP cameras at 720p 30 fps kept every frame; 64 lost about a
  fifth. The numbers are in [service.md](service.md#ip-cameras-what-was-measured).
- A camera address can carry a password. The service never prints or returns it, and keeps it in memory only,
  except that with `FP_CAMERAS_EDIT` it writes it to the camera list file. It arrives over the WebSocket in the
  clear.
- Up to 64 faces are detected per frame.
- Up to 300 stored faces (`label` 0 to 299). They are forgotten when the pipeline stops, unless `FP_DB` is set.
- With `FP_DB`: one face per person slot. A face is taken from live video, or from a photo file with
  `fastpipe/service/enroll_photo.py` ([service.md](service.md#a-face-from-a-photo-file)). The page has no button
  for `forget`.
- The service has no login. By default it listens only on the machine's own loopback address, so it is reachable
  only from that machine or through an ssh tunnel (`start.sh` sets one up). `FP_HOST` changes the address; whoever
  can reach the port can run the pipeline and, with `FP_CAMERAS_EDIT`, change the camera list.

## Underneath: the pipeline's own interface

`bridge.py` is a thin layer over `fastpipe --live`. If you run the pipeline without the bridge, the same data flows
through three plain channels:

| Channel | Carries |
|---|---|
| One named pipe per camera | Frames in. Each is `FPAU` (4 bytes), the byte count (unsigned 32-bit), the frame number (unsigned 64-bit), then the H.264 access unit. Little-endian |
| Standard output | The result lines and the `ready`, `camera`, `zones`, `enrolled` and `enroll_failed` events, as shown above, one per line. `enrolled` also carries the stored face: `emb` (Base64 of the 512 half floats, 1024 bytes) and `img` (Base64 of the `img_w` x `img_h` RGB picture it was made from). `{"event":"face","label":2,"ok":true,"empty":false}` answers a `G` command |
| Standard input | Commands, one per line: `Z <cam> <zones> {<id> <points> x y x y ...}` sets zones, `E <cam> <track> <label>` stores a face, `G <label> <Base64 of 1024 bytes>` loads one that was stored before (`G <label> -` empties the slot), `C <cam> <address or path>` reads that camera from the network or from a file (the address is the rest of the line, so a path may hold blanks; an address with no `://` is a video file, played at its own frame rate and started again at its end; `C <cam> -` goes back to the camera's pipe), `V <cam> <0, 1 or 2>` sets that camera's video: 0 off, 1 the camera's own video pieces (network cameras), 2 pieces with the boxes drawn in the picture (every camera), `N <label> <Base64 of the name in UTF-8>` gives the name to write beside a face matched to that label in the drawn video (`N <label> -` removes it), `ZN <cam> <zone id> <Base64 of the name>` the same for a zone (a `Z` line for that camera clears its zone names, so send the `ZN` lines after it), `Q` stops (and so does the end of the input). `N` and `ZN` get no answer |
| Files in the `--live-video` folder | A camera's video, in the layout of the binary message above. Mode 1: about a second per file, `cam<N>.<k>.fpv`, and the pipeline keeps a camera's newest 4. Mode 2: about 0.2 s per file, `cam<N>.d<k>.fpv`, codec byte 0x81, and the newest 20 are kept. Each is announced on standard output as `{"event":"video","cam":0,"file":"<path>","seq":510,"n":30,"key":1,"bytes":123456}`, with `,"drawn":1` added for mode 2; the reader deletes the file. If the pipeline cannot make drawn video for a camera it prints `{"event":"video_failed","cam":0,"detail":"..."}` and stops trying for that camera. The bridge never passes either line on, because they can hold a path |

`test/live_run.py` is a working example of this; it runs pushed and IP cameras together. `GET /presence` is made by
`presence.py` from the result lines, so it exists only with the bridge.
