# Project knowledge for Claude

Claude Code loads this file when it works in this repository. It holds what is not obvious from the code. The notes
it was built from are in `.claude/memory/`.

## What is where

| Path | Content |
|---|---|
| `fastpipe/` | Main code only. The GPU-resident pipeline (C++17, CUDA, TensorRT): `src/`, `CMakeLists.txt`, `setup/`. The service and camera page (`service/`: `bridge.py`, `presence.py`, `faces.py`, `enroll_photo.py`, each with its parts in a `<name>_parts/` folder, `index.html`, and the operator dashboard in `dashboard/`). The recorder and database migrations (`recorder/`) |
| `fastpipe-dev/` | Everything else: the service's start scripts and tests (`live/`), the Docker files and health check (`deploy/`), the detector's model file and its licence (`models/`), PostgreSQL with its backup and the recorder's tests (`recorder/`, `docs/recorder.md`), the model comparison (`benchmarks/models/`), measuring and checking scripts (`tools/`) |
| `docs/` | Every document. The root `README.md` lists them |

The original Triton-based pipeline (`src/`, `client/`, `proto/`, its documents, sample photos and clips) was removed
from `main` on 3 December 2026 at the owner's request. It is in the git history up to commit `6738c76`.

## Rules the owner set

1. **Three folders, no more.** `fastpipe/` holds the main code: the pipeline (`src/`, `CMakeLists.txt`, `setup/`)
   and, since 6 December 2026 at the owner's request, the tested service (`service/`) and recorder (`recorder/`).
   No benchmarks, evaluators, test scripts or documents there. `docs/` holds every document.
   `fastpipe-dev/` holds everything else. Do not add a folder or a loose file at the repository root.
2. **Folders, not loose files.** Inside `fastpipe-dev/`, put each new file in a folder named for its purpose. Keep
   the indexes current: the document table in the root `README.md`, the file tables in `docs/service.md`,
   `docs/docker.md` and `docs/model-results.md`, and `docs/tools.md`.
3. **This repository is public.** Never commit machine addresses, ssh users or host keys
   (`fastpipe-dev/live/local.env`, `fastpipe-dev/live/laptop_known_hosts`), pictures or clips that show faces, model
   weight files, or `.env` files. One exception, at the owner's request on 6 December 2026: the detector file
   `fastpipe-dev/models/det_r384.onnx`, with the AGPL-3.0 text beside it. No other model file without being asked.
4. **Changes go in by branch and pull request.** Do not push to `main` and do not merge unless asked.
5. **Docs are plain and short.** Lead with the result, and say what was not tested.
6. **The architecture page follows the code** (owner's rule, 6 December 2026). Whoever changes the code updates
   `docs/system-architecture.html` in the same pull request: the drawing, the piece that changed, and the tested
   and not tested lists. The page covers every component, each with why it is there, what it does, why that choice
   was made over the alternatives, and where it stops. Write it in simple English and keep the technical details:
   names, numbers, formats, file paths. If the reason for a choice was never recorded, say so; do not make one up.
   The owner's claude.ai page "fastpipe architecture" is a copy of this file: publish it again after a change.

## Facts to know before changing things

- **Recogniser:** EdgeFace-S is the default. ArcFace R50, EdgeFace-Base and MobileFaceNet are selectable with `--rec`.
  Each recogniser engine has a `.thr` file with its own match thresholds; cosine scores are not comparable between
  models (`fastpipe/setup/build_engines.sh` writes them, `load_thresholds` in `fastpipe/src/main.cpp` reads them).
- **What EdgeFace-S buys and costs:** 40 dense 720p cameras at 35% GPU against 94% with ArcFace R50, and it still
  passes at 64. At the same false-match rate it re-matches the same face less often (28% against 42% one second
  apart on the test clips). Numbers and method: `docs/model-results.md`.
- **Matching in the pipeline is far below test-set accuracy for every model.** Faces are cut out by their box with no
  landmark alignment, most faces in the test clips are under 32 px wide, and a failed re-check clears the name.
- **Detector:** YOLOv8n-face at 640x384. It misses faces wider than about 400 px of a 720p frame; `--det-zoom` works
  around that for close-up cameras.
- **Licences:** none of the model weights can go into a commercial product as they are (YOLOv8n-face is AGPL-3.0,
  EdgeFace is CC BY-NC-SA 4.0, the InsightFace weights are non-commercial).
- **The service** is `fastpipe/service/bridge.py` over `fastpipe --live`: one session at a time, up to 16 cameras
  (`FP_MAX_CAMS`, at most 64), no login. A camera is an IP camera read over RTSP by the pipeline itself (H.264 or
  H.265, its own size, reconnects by itself), a video file on the machine (a clip in `FP_CLIPS` or an upload
  through `POST /upload`; the pipeline plays it at its own frame rate, in a loop; not allowed in `FP_CAMERAS`),
  or video pushed by a browser. `GET /presence` gives one record per
  camera, zone and second (`fastpipe/service/presence.py`). Endpoints, data formats and the `/healthz` and
  `/readyz` probes are in `docs/api.md`.
- **Two ways to run a session.** A client starts it and it ends when that client's WebSocket closes. Or
  `FP_CAMERAS` names a JSON camera list: the service then runs those cameras with nobody connected, restarts the
  pipeline when it dies, and clients only watch, set zones and name faces.
- **Changing the camera list from the page:** with `FP_CAMERAS_EDIT=1` as well, clients may add and remove
  cameras (`camera_add`, `camera_remove`). The service writes the file and starts the pipeline again: about 10
  seconds without results on the test GPU, and names are lost. No login. Run on the GPU by script, in the page
  only against the stand-in, never in the container.
- **Video back to clients has the boxes drawn in** (`FP_VIDEO=drawn`, the default; owner's request, 7 December
  2026: the browser should only play). For each camera somebody watches (`V <cam> 2`), `fastpipe/src/annotate.cpp`
  copies every decoded frame on the GPU, pairs it with the boxes of the same frame number, draws boxes, track
  numbers, names and zone outlines with kernel K9 (5x7 dot font, ASCII only) and encodes it with NVENC
  (`h264_nvenc`, a key frame a second, files of about 0.2 s, format `FPV1` with codec byte `0x81`). The bridge
  forwards each file as one binary message; the page plays it with WebCodecs and keeps the result lines for
  clicks, the people list and zone counts. Names reach the pipeline as `N` and `ZN` lines. `FP_VIDEO=raw` is the
  older way, for IP cameras only: the camera's own video in one-second files (`V <cam> 1`), boxes drawn by the
  page. `GET /config` tells a client which.
- **What drawn video costs** (Tesla T4, 7 December 2026, pipeline alone): about 3% of the encoder, 66 MiB of GPU
  memory and 1 to 2% of a CPU core per watched 720p camera; 32 of 32 watched left every camera at 29.9 results a
  second with the encoder 77% busy. When many start at once the video starts 0.5 to 2.6 s late and about 75
  frames per camera are left out, once. "GPU busy" on that machine varies by up to 8 points between equal runs.
  Through the service on the T4 (three cameras: IP camera, clip, upload) names and zone names were in the
  picture, and the page in Chrome showed a frame 0.3 s after it reached the browser. Table: `docs/pipeline.md`.
- **The operator dashboard** is `fastpipe/service/dashboard/`, served at `/dashboard/` as static files. Its
  `index.html`, `astryx.css` and `report-controls.js` are built by `fastpipe-dev/agent-tools` (`npm run
  build:dashboard`): do not edit them by hand. Without a camera list it adds cameras itself (an RTSP address, this
  device's camera, a test clip) in a session the page owns: 8 slots, gone when the page closes, nothing saved.
  Zones are rectangles that may not overlap; that is the page's rule, the service takes any polygon. Register
  faces uses this device's camera. None of it works with `FP_CAMERAS`. A tab out of view keeps two seconds of
  video at most and stops asking for video after 15 s. Run on a T4 on 11 December 2026 with test clips and a
  stand-in for the webcam; the owner used it in Chrome with a real webcam. Never with a real IP camera, and not from
  the container image. Screens and
  rules: `docs/dashboard-ui/design.md`.
- **Faces kept between runs:** with `FP_DB` (PostgreSQL, `psycopg` 3) and `FP_FACE_KEY`, the bridge writes each
  named face (embedding and 112x112 picture, encrypted with pgcrypto) into the recorder's `face_templates` and
  loads every one into the pipeline at each start (`fastpipe/service/faces.py`, migration `002_faces.sql`,
  pipeline control line `G <label> <Base64 row>`). `forget` removes one. Neither the key nor an embedding may
  reach a log or a client. Run once on a T4 in the cloud on 6 December 2026 with one stand-in camera
  (`fastpipe-dev/live/test/faces_run.py`); not in the container (no `psycopg` there), not on the laptop, not in
  the page.
- **A face from a photo** (`enroll_photo`, 11 December 2026): one WebSocket command that names an upload (a short
  video of the picture) and a person, and no camera. Every session a client starts gives the pipeline one slot
  more than its cameras; the service plays the upload there, stores the face and hides everything of that slot
  from clients and `GET /presence` (`fastpipe/service/bridge_parts/sessions/photo.py`). It uses the running
  session, whoever started it, and starts one with no cameras when none runs. `enroll_photo.py` and
  `POST /people` send it. Not with `FP_CAMERAS`. Run on a T4 without a database (3.0 s into a running session);
  `POST /people` was not run again after the change.
- **Service tests without a GPU:** `fastpipe-dev/live/test/test_bridge.py` runs the bridge against
  `fake_fastpipe.py` (66 tests, about 90 seconds). `test_faces.py` beside it needs a PostgreSQL at `FP_TEST_DB`
  for most of its 15 tests.
- **IP cameras were tested only with a stand-in RTSP server** (`fastpipe-dev/live/test/rtsp_server.py`), never with a
  real camera: 48 cameras at 720p 30 fps keep every frame on the test GPU, 64 lose about a fifth. A camera list of
  16 ran 15 minutes in the container with flat memory. The page played drawn video from a T4 on 7 December 2026 (Chrome on
  a Mac, two cameras, one viewer); `raw` video in the page was tried against the stand-in pipeline only. The table and the not-tested list are in
  `docs/service.md`.
- **Docker:** `fastpipe-dev/deploy/`. The image takes TensorRT from the host by default (mounted at `/opt/tensorrt`,
  662 MB image); `TENSORRT=bundled` puts it in the image. Built and run on the test machine on 3 December 2026.
  Built again from the drawn-video code on a T4 on 7 December 2026; only `fastpipe` was run in that build, not
  the entry script, the bridge or the health check.
  Docker restarts a crashed container but not an unhealthy one; `docs/supervision.md` compares the ways
  to fix that. `docs/docker.md` says what has and has not been tested.
- **Tesla T4:** ran once on a Google Cloud spot instance (Ubuntu 22.04, FFmpeg 4.4, no Docker): 32 stand-in
  cameras at full rate with the GPU 84% busy. The build covers `75;86` since then. That image's driver lacked
  `libnvcuvid.so.1` (package `libnvidia-decode-<driver>-server`), without which no H.264 stream decodes. Details:
  `docs/pipeline.md`.
- **Test machine:** a Windows 11 laptop with an RTX 3060 Laptop GPU (6 GB), running WSL2 Ubuntu 24.04 with CUDA 12.6
  and TensorRT 10.16. Scripts in `fastpipe/setup` and `fastpipe-dev/tools` carry its paths (`E:\bench`,
  `/root/fastpipe`).

## Working on the test machine: what went wrong before

- Long commands over ssh get cut off. Start them detached, write to a log file, and poll the log.
- WSL is killed with a kernel panic ("fatal machine check") when Windows cannot give it memory. On the test laptop
  that happens early, because its C: drive is full and the paging file cannot grow. Seen from ssh, the error mentions
  a deleted network name. Keep the Linux file cache small during heavy disk work (`echo 1 > /proc/sys/vm/drop_caches`
  in a loop), compile with few parallel jobs, and run evaluations one model per process.
- WSL shuts down when no `wsl.exe` session is attached, and a process started from a session dies with it. Start long
  jobs with `systemd-run` and keep one session open.
- One GPU: run one measurement at a time, or the timings mean nothing.
- TensorRT engines are tied to the GPU and the TensorRT version. Build them on the machine that runs them.
