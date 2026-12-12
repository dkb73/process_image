# The service in Docker (`fastpipe-dev/deploy/`)

Runs the face-recognition service in a container: the `fastpipe` pipeline with `bridge.py` in front of it, on one
NVIDIA GPU, with a health check.

**Status: built and run on one GPU machine** (3 December 2026): a Windows 11 laptop with an RTX 3060 Laptop GPU,
WSL2 Ubuntu 24.04, Docker Engine 29.1.3 and NVIDIA Container Toolkit 1.19.0. The image is 662 MB. The container built
its engines, decoded video on the GPU and returned results for a two-camera session of pushed video and for sessions
of 3 to 48 IP cameras read over RTSP. With a camera list it ran 16 cameras for 15 minutes and came back by itself
after its pipeline was killed. Both probes behaved as described. No real IP camera was used, and
`docker-compose.yml` was never run. What was and was not covered is under
[Tested and not tested](#tested-and-not-tested).

## Files

In `fastpipe-dev/deploy/`:

| File | Purpose |
|---|---|
| `Dockerfile` | Two stages. The build stage compiles `fastpipe`. The runtime stage holds what is needed to run it and the bridge |
| `Dockerfile.dockerignore` | What is sent to the builder: only the files the Dockerfile copies. Read by BuildKit only |
| `docker-compose.yml` | GPU access, port, volumes, restart policy and health check |
| `entrypoint.sh` | Runs when the container starts: builds missing engines, then starts the bridge |
| `healthcheck.py` | The container's health check: asks `/readyz` and prints what failed |
| `host_tensorrt.sh` | Run once on the host: puts the host's TensorRT in one folder that can be mounted into the container |
| `.gitignore` | Keeps your own `.env` out of git |

The image packages the pipeline in `fastpipe/` ([pipeline.md](pipeline.md)) and the bridge and its page in
`fastpipe/service/` ([service.md](service.md)). What to run the container under so that it is restarted when it is
unhealthy, and how to monitor it, is in [supervision.md](supervision.md).

## What the host needs

- An x86-64 Linux machine with an NVIDIA GPU of the RTX 30 series or a Tesla T4. `fastpipe` is compiled for compute
  capabilities 8.6 and 7.5 (`CMAKE_CUDA_ARCHITECTURES 75;86`). The image was built and run only on an RTX 3060; on
  a T4 the pipeline ran without Docker ([pipeline.md](pipeline.md#on-a-tesla-t4-in-the-cloud)).
- An NVIDIA driver that supports CUDA 12.6.
- Docker Engine and the NVIDIA Container Toolkit. Docker Compose is optional; the `docker run` line below does the
  same.
- **TensorRT 10 on the host** (the default; see [TensorRT](#tensorrt-from-the-host-or-in-the-image)). The image does
  not carry it.
- The ONNX model files in one folder: `det_r384.onnx` and the recogniser's file (`rec_edgeface_s.onnx` for the
  default). The detector file is in this repository at `fastpipe-dev/models/det_r384.onnx`; the recogniser's is
  not. [pipeline.md](pipeline.md) says where they come from and what their licences allow.
- About 15 GB of free disk for the build: the build stage's CUDA image is 11.5 GB. It is not part of the result.

## Build and run

Run these in the project root. The build context is the project root.

```bash
sudo fastpipe-dev/deploy/host_tensorrt.sh /opt/tensorrt  # once: the host's TensorRT in one folder
docker build -f fastpipe-dev/deploy/Dockerfile -t fastpipe:local .
docker run -d --name fastpipe --gpus all --restart unless-stopped \
  -p 127.0.0.1:8765:8765 \
  -v /path/to/onnx:/models:ro \
  -v /opt/tensorrt:/opt/tensorrt:ro \
  -v fastpipe_engines:/opt/fastpipe/engines \
  fastpipe:local
docker logs -f fastpipe                                    # watch the first start
```

Then open `http://localhost:8765` on the GPU machine. From another machine, see [Reaching the page](#reaching-the-page).

With Compose (not run on the test machine, which has no Compose plugin):

```bash
export FP_MODELS_DIR=/path/to/onnx            # the folder with the ONNX files
export FP_TENSORRT_DIR=/opt/tensorrt          # the host's TensorRT folder
docker compose -f fastpipe-dev/deploy/docker-compose.yml up -d --build
```

## TensorRT: from the host or in the image

TensorRT is what runs the two models, and `fastpipe` cannot start without its library. It is also large: 3.4 GB
installed, most of it the libraries that build engines. The Dockerfile's `TENSORRT` build argument says where it
comes from.

| `TENSORRT=` | Image size | What the host must provide |
|---|---|---|
| `host` (default) | 662 MB, measured | TensorRT 10 in one folder, mounted at `/opt/tensorrt` |
| `bundled` | about 4 GB, estimated from the package size; this variant was not built | Nothing |

**`host`.** The container expects `/opt/tensorrt/lib` (with `libnvinfer.so.10`) and `/opt/tensorrt/bin/trtexec`.

- If TensorRT came from NVIDIA's apt packages, its files sit among the system libraries. `host_tensorrt.sh` gathers
  them into one folder as hard links, which take no extra space. Run it again after TensorRT is upgraded.
- If TensorRT was unpacked from NVIDIA's tar file, that folder already has `lib/` and `bin/`: mount it as it is.
- The host's TensorRT must have the same major version the pipeline was compiled against (10; `TRT_VERSION` in the
  Dockerfile), and must run on Ubuntu 24.04's C library, since it runs inside the container.
- Without the mount the container still starts. The log says what is missing and `/readyz` answers 503 on the
  `libraries` check.
- Engines are built with the host's TensorRT. After upgrading it, delete the engines volume so they are built again.

**`bundled`.** `docker build --build-arg TENSORRT=bundled ...`. The image then holds TensorRT and needs no mount. With
Compose, change two lines of `docker-compose.yml`: `TENSORRT: host` to `TENSORRT: bundled`, and delete the
`/opt/tensorrt` volume line.

## The first start builds the engines

A TensorRT engine only works on the GPU model and the TensorRT version it was built with. So the image holds no
engines. `entrypoint.sh` builds the two the service uses (detector and recogniser) with
`fastpipe/setup/build_engines.sh` and stores them in the `engines` volume.

- This takes minutes: about 5 on the test machine (detector 3.5 minutes, recogniser 1.3).
- **Nothing listens on the port until the build is done.** The health check allows 15 minutes for it
  (`start_period`). Raise that if your build takes longer.
- Later starts find the engines in the volume and start the bridge at once.
- If the build cannot be done (no GPU, no ONNX file, volume not writable), the log says why. The bridge still starts,
  and `/readyz` answers 503 and names the missing file.

**After you change the GPU or the TensorRT version of the image, delete the engines.** Old engines are still files,
so `/readyz` cannot tell that they no longer load. `docker compose -f fastpipe-dev/deploy/docker-compose.yml down`, then
`docker volume rm fastpipe_engines`, then start again. `FP_SELFCHECK=1` catches this case at start-up.

## Settings

For Compose, set these in the shell or in a `.env` file beside `docker-compose.yml`. With `docker run`, pass the
same names with `-e`, the two folders with `-v` and the published address with `-p`, as in the command above.

| Variable | Default | Meaning |
|---|---|---|
| `FP_MODELS_DIR` | none, required | Host folder with the ONNX files, mounted read-only at `/models` |
| `FP_TENSORRT_DIR` | none, required | Host folder with TensorRT (`lib/` and `bin/trtexec`), mounted read-only at `/opt/tensorrt` |
| `FP_REC` | `rec_edgeface_s_fp16.plan` | Recogniser engine. The engine is built from the ONNX file of the same name: `rec_r50_fp16.plan` from `rec_r50.onnx`, `rec_r50_int8.plan` from `rec_r50_int8.onnx` |
| `FP_PUBLISH` | `127.0.0.1:8765` | Host address and port the service is published on |
| `FP_SELFCHECK` | `0` | `1`: load both engines once at start-up before reporting ready. Adds about 7 seconds |
| `FP_MAX_CAMS` | `16` | Most cameras one session may ask for, at most 64 |
| `FP_CAMERAS_FILE` | unset | Compose only: a JSON camera list on the host. The service then runs those cameras by itself, with or without a client. Also remove the `#` in front of its volume line in `docker-compose.yml`. With `docker run`: `-v /path/cameras.json:/config/cameras.json:ro -e FP_CAMERAS=/config/cameras.json` |
| `FP_CAMERAS_EDIT` | `0` | `1`, with a camera list: clients may add and remove cameras from the page and the service writes the file. Mount a folder instead of the file, see IP cameras below. Not run in the container |

The bridge reads more variables (timings of the readiness rules, folders). They are listed in
[service.md](service.md) and can be added under `environment:`.

## Health probes

Both are plain `GET` requests on the service port and need no login.

| Probe | Answers | Use it for |
|---|---|---|
| `/healthz` | 200 whenever the bridge can answer. It checks nothing else and makes no GPU call | Liveness: is the process there |
| `/readyz` | 200 when the service can run a session, else 503. The JSON body lists every check | Readiness, and the container's health check |

`/readyz` fails when any of these is true:

- the `fastpipe` binary, the detector engine, the recogniser engine or its `.thr` threshold file is missing;
- a library `fastpipe` needs is not found, which is what a missing TensorRT mount looks like;
- `nvidia-smi` lists no GPU, or does not answer within 5 seconds (one answer is reused for 10 seconds);
- a session is open and `fastpipe` has exited on its own, has not reported ready within 60 seconds, or has returned
  no result for more than 10 seconds while frames kept going in or an IP camera was online;
- a camera list is set and `fastpipe` has ended and waits to be started again;
- `FP_SELFCHECK=1` and the start-up engine load is still running or has failed.

A session that is open but receives no frames is ready. The body format, every field and the exact rules are in
[service.md](service.md#health-probes).

```bash
curl -s http://localhost:8765/healthz
curl -s http://localhost:8765/readyz
docker inspect --format '{{json .State.Health}}' fastpipe-fastpipe-1      # the last health-check results and reasons
```

What the probes do not show on their own: that CUDA, TensorRT and NVDEC work. `nvidia-smi` only shows that the
driver answers. `FP_SELFCHECK=1` adds proof that both engines load; a session that returns results proves the rest.

## What restarts on what

With this Compose file and nothing else:

| Event | What happens |
|---|---|
| The bridge exits or is killed | The container exits. Docker starts it again (`restart: unless-stopped`). The engines are in the volume, so it is back in seconds |
| The machine reboots, or the Docker daemon restarts | The container starts again, unless you had stopped it by hand |
| `fastpipe` crashes during a session | The container keeps running. The page receives `{"event":"stopped","code":...}`. `/readyz` answers 503 until that page stops, starts again or disconnects. The next `start` launches a new `fastpipe` |
| The camera list cannot be used (not found, not JSON, a bad entry) | The bridge stops at start-up, so the container exits and Docker starts it again, over and over. No probe ever answers; `docker logs fastpipe` gives the entry and the reason |
| `fastpipe` crashes under a camera list | The container keeps running. The bridge starts `fastpipe` again after 2 seconds, then 4, 8, 16, and every 30 seconds while it keeps failing. `/readyz` answers 503 during each wait, so Docker calls the container `unhealthy` only when that goes on for about 90 seconds |
| `/readyz` answers 503 three times in a row (about 90 seconds) | Docker marks the container `unhealthy`. **Docker does not restart it.** |
| The GPU disappears from the container | `/readyz` fails on the `gpu` check and the container becomes `unhealthy`. It stays that way until someone restarts it |
| `docker compose stop` or `down` | The bridge gets SIGTERM and exits at once. A running `fastpipe` ends with it. The container stays stopped |

Docker's restart policy acts on a process exit, not on health. To have an unhealthy container restarted, and to be
told about it, see [supervision.md](supervision.md).

## Reaching the page

**The bridge has no login.** Whoever can reach the port can start the pipeline, send it video and read the probes,
which show file paths and the GPU name. For that reason the Compose file publishes the port on the host's loopback
address only.

- From another machine, tunnel: `ssh -L 8765:127.0.0.1:8765 <user>@<gpu-machine>`, then open `http://localhost:8765`.
- To open it to a network, set `FP_PUBLISH=0.0.0.0:8765` and put it behind something that has a login and TLS. The
  page needs TLS anyway: browsers give a page the camera and the video encoder only on `https` or `localhost`.
- A reverse proxy must pass the `Host` header and the WebSocket upgrade through unchanged. The bridge refuses a
  WebSocket whose `Origin` does not match `Host` (HTTP 403). This check is unchanged. No proxy was tested.

Inside the container the bridge listens on all interfaces (`FP_HOST=0.0.0.0`), which is what lets Docker forward the
port. Outside a container the default is still loopback.

## IP cameras

The container connects to IP cameras itself (RTSP over TCP), so each camera's address must be reachable from inside
it. On Docker's default network that covers cameras on the host's network. A camera served by the host itself is at
the Docker gateway address (`docker network inspect bridge`), not at `127.0.0.1`. Nothing needs publishing for this:
the connections go out.

**A camera list.** By default a client starts the cameras and they stop when it disconnects. To have the service
run them by itself, give it a file (`FP_CAMERAS_FILE` under Settings):

```json
[{"url": "rtsp://user:password@192.168.1.20:554/stream1", "id": "gate"},
 {"url": "rtsp://192.168.1.21/live", "id": "lobby"}]
```

While a client takes a camera's video, the pieces pass through `/tmp/fplive` in the container's own writable
layer, at the camera's bit rate (drawn video: about 2 Mbit/s for 720p), and are deleted as they are sent.
Uploaded video files are kept there too, in `/tmp/fplive/uploads`: at most 8 files of at most 512 MB each
(`FP_UPLOAD_MAX_MB`), deleted when their session ends.

**Changing the list from the page** (`FP_CAMERAS_EDIT=1`). The service then writes the file, so mount the folder
that holds it, writable by uid 10001, in place of the single read-only file:

```bash
-v /path/config:/config -e FP_CAMERAS=/config/cameras.json -e FP_CAMERAS_EDIT=1
```

The file need not exist: the service starts with no cameras and creates it at the first change. In Compose, set
`FP_CAMERAS_EDIT=1` and use the folder line in `docker-compose.yml`. **This was not run in the container**; it
was run on the same machine outside it. There is no login: publish the port only where everybody may change
the cameras.

The file holds the cameras' passwords. Keep it out of git and readable only by you and by uid 10001, the user the
service runs as. The format and what clients may then do are in
[api.md](api.md#cameras-the-service-runs-by-itself-fp_cameras).

## How the image is put together

- **Base images:** `nvidia/cuda:12.6.3-devel-ubuntu24.04` to build, `nvidia/cuda:12.6.3-base-ubuntu24.04` to run. This
  is the Ubuntu and CUDA version the pipeline was measured on.
- **TensorRT:** the build stage installs 10.16.1.11 from NVIDIA's apt repository (the version
  `fastpipe/setup/wsl_trt_install.sh` installs) to compile against. The runtime image has none unless it is built
  with `TENSORRT=bundled`.
- **FFmpeg:** 6.1 from Ubuntu's packages. It finds the NVIDIA decoder (NVDEC) at run time through `libnvcuvid`, which
  the NVIDIA Container Toolkit adds to the container only when the `video` capability is asked for. The image and
  the Compose file set `NVIDIA_DRIVER_CAPABILITIES=compute,utility,video`. The `nvidia/cuda` images leave `video` out.
  Video with the boxes drawn needs the GPU's encoder too: Ubuntu's `libavcodec60` has `h264_nvenc`, and the same
  `video` capability adds the driver's `libnvidia-encode.so.1`. Nothing was added to the image for it.
- **In the runtime image:** the CUDA runtime library, FFmpeg's libraries, Python for the bridge, `tini`, the
  `fastpipe` binary, `build_engines.sh`, `bridge.py`, `presence.py`, `index.html` (and, since 10 December 2026, the `*_parts/`
  folders that hold the parts of the service's Python files; since 11 December 2026 the `dashboard/` folder, in an
  image that was not built yet), `entrypoint.sh` and
  (added 8 December 2026 for `POST /people`) `enroll_photo.py`, the `ffmpeg` program and `python3-psycopg`,
  (added 11 December 2026) `/opt/fastpipe/recorder/` with the recorder, the person search and the migrations,
  `healthcheck.py`. No compiler, no headers, no models, no engines.
  The sizes are from before those three were added and were not measured again. Of the 662 MB, 225 MB is Python, `tini` and FFmpeg's libraries, 162 MB the CUDA base, 88 MB Ubuntu, and 1 MB the
  pipeline.
- **User:** the service runs as `fastpipe` (uid 10001), not root. A bind-mounted engines folder must be writable by
  that uid; the named volume in the Compose file already is.
- **Build arguments:** `TENSORRT` (`host` or `bundled`), `JOBS` (parallel compile jobs; empty means one per CPU,
  use `2` on a machine short of memory), `CUDA_VERSION`, `UBUNTU_VERSION`, `TRT_VERSION`, and `RUNTIME_FLAVOR`
  (`base`; use `runtime` if the build stops with "libraries missing").
- **Builder:** the Dockerfile builds with BuildKit and with Docker's older builder (a plain `docker.io` install
  without the buildx plugin), which is what the test machine has.

`Dockerfile.dockerignore` is named that way on purpose. The build context is the project root, and BuildKit reads
`<Dockerfile>.dockerignore` beside the Dockerfile before any `.dockerignore` in the context root. So no file has to
be added to the project root.

## Tested and not tested

**On the GPU machine** (see Status for what it is), with the image built as `TENSORRT=host`, `JOBS=2`:

| What | Result |
|---|---|
| Image build | Succeeded with Docker's older builder. 662 MB |
| First start | The entrypoint built both engines with the host's `trtexec`. The port opened 4 minutes 56 seconds after the container started |
| `/healthz` | 200 |
| `/readyz` | 200, every check passing: binary, libraries, both engines, thresholds, GPU, self-check, session |
| `FP_SELFCHECK=1` | Passed: engines loaded in 6.4 seconds |
| Two-camera session through the published port | 358 of 361 frames per camera came back in 12 seconds (the last 3 were in flight at stop), 21.5 faces per frame, 23 to 26 ms in the pipeline per frame. Video was decoded by NVDEC inside the container |
| Zones and naming in that session | 7,178 of 7,179 zone values matched the expected zone; enrolment was accepted and the name appeared on both cameras |
| `fastpipe` killed during a session | `/readyz` went from 200 to 503 (`session` `exited`, exit code -9), the client received `stopped`, and `/readyz` returned to 200 when the client left. The container was not restarted |
| The container's main process killed | Docker restarted the container (restart count 1). `/readyz` answered 200 again after 12.6 seconds, with the engines reused from the volume |
| Docker's own health state | `healthy` after the first start and after the restart |
| Image rebuilt with IP camera input | 662 MB as before. Started with the engines kept in the volume: `healthy` after 15 seconds |
| 3 IP cameras outside the container (720p H.264, 1080p H.265, one attached 8 seconds in), with zones and a name | Each online about 1 second after it was asked for; 29.9 results per second per camera; `/readyz` 200 with the three cameras listed; `/presence` gave one record per camera, zone and second, and the name in 10 of them |
| 16 IP cameras (720p H.264, 30 fps) | 29.7 results per second on every camera for 25 seconds; `/readyz` 200; container `healthy`, restart count 0 afterwards |
| The page with two IP cameras | Boxes, zones and the camera's size, frame rate and codec shown; no browser error. This was before video came back to the page |
| Image rebuilt with video back and the camera list | 662 MB. `healthy` about 20 seconds after the start; `FP_SELFCHECK=1` passed in 12.1 seconds |
| 3 IP cameras with video, zones and a name | A piece of video every second per camera, 806, 806 and 677 frames in 25 seconds, each with the number of a result the client had received; `/readyz` 200 |
| 32 and 48 IP cameras (`FP_MAX_CAMS=48`), 30 seconds each | 29.8 results per second on every camera; GPU 40% and 80% busy, its video decoder 55% and 95%; container `healthy` afterwards |
| 48 IP cameras again, image rebuilt after the frame-rate fix | 29.9 results per second on every camera for 45 seconds; each camera announced once, at 30 fps (the run above had announced 8 of them a second time at a wrong rate); GPU 76%, video decoder 90% |
| Camera list of 16 cameras (`FP_CAMERAS`, the file mounted at `/config`) | With no client: `/readyz` 200 and 273 `/presence` records 20 seconds after `healthy`. No camera address in `docker logs` |
| The same for 15 minutes, one client taking the video of all 16 | 30.0 results per second on every camera; 908 pieces of video per camera, none malformed. `fastpipe` stayed at 2,216 MB, the bridge at 27 to 28 MB, GPU memory at 1,698 MiB |
| `fastpipe` killed under the camera list | `/readyz` 503 (`restarting`) one second later; 200 with 16 of 16 cameras online within 20 seconds. The container was not restarted and stayed `healthy` |
| Image built again after the Docker files moved to `fastpipe-dev/deploy/` | Built in 34 seconds: the compile step came from Docker's cache, because the pipeline's sources were the ones of the build before (the four comment lines changed since were not in it). Started beside the running container on another port: `healthy` after 18 seconds, `FP_SELFCHECK=1` passed, `/readyz` 200, the page served with its camera form |

The one zone value that did not match is a face whose centre lies on a zone edge. The likely reason is that the test
client rounds it to the other side; this was not verified.

**On a Mac, without a GPU**, against stand-ins for `fastpipe`, `nvidia-smi` and `trtexec`:

- The probes: engine file missing, threshold file missing, binary not executable, no `nvidia-smi`, `nvidia-smi`
  failing or hanging, `fastpipe` not answering or never ready, input paused and resumed, self-check failing.
- `entrypoint.sh`: no GPU, build fails, second start, another recogniser, no ONNX file, `.thr` file gone, engines
  folder not writable. These ran before the host-TensorRT change and were not repeated after it.
- `healthcheck.py`: exit code 0 on 200, exit code 1 with the reasons on 503.
- `docker compose config` (Compose 5.0.1) accepts the current `docker-compose.yml`, with and without
  `FP_CAMERAS_FILE`.
- The bridge with and without a camera list: `fastpipe-dev/live/test/test_bridge.py`, 66 tests.

**Not run, so not known to work:**

- **`docker-compose.yml`.** The test machine has no Compose plugin; the container was started with `docker run`
  and the same mounts and variables. The commented-out camera-list volume line was therefore never used.
- **`TENSORRT=bundled`.** Never built to the end. Its size is an estimate.
- **BuildKit and `Dockerfile.dockerignore`.** The build used the older builder, which does not read that file, on a
  folder that held only the needed files.
- **An unhealthy container.** That Docker marks it `unhealthy` and leaves it running is what Docker documents; no
  probe was made to fail three times in a row here. The same goes for a camera list whose pipeline keeps failing,
  and for a camera list that cannot be read.
- **The GPU disappearing, a reboot of the machine, and a missing TensorRT mount** on the real image.
- **A reverse proxy**, and listening on a network address other than the host's loopback.
- **Changing the camera list from the page** (`FP_CAMERAS_EDIT`) in the container, and its folder mount.
- **A real IP camera.** The cameras were recorded clips served over RTSP by `fastpipe-dev/live/test/rtsp_server.py`
  on the same machine. 64 cameras were measured outside the container only
  ([results](service.md#ip-cameras-what-was-measured)).
- **The page against the container with video back.** The page's video playback was tried on a Mac against a
  stand-in for `fastpipe`, not against the GPU.
- **More than 15 minutes** of running.
- **The image's entry script, service and health check since 6 December 2026.** The service moved to
  `fastpipe/service/`: the Dockerfile, its ignore file and `entrypoint.sh` name the new paths (in the image:
  `/opt/fastpipe/service/bridge.py`). On 7 December 2026 the image was built from the code with drawn video on a
  Tesla T4 in the cloud (665 MB, compiled without a warning), and `fastpipe` ran in it with engines and TensorRT
  from the host: 32 cameras with drawn video for all of them, started by a test script
  ([results](pipeline.md#video-with-the-boxes-drawn-before-and-after)). The container was then started the
  normal way, `entrypoint.sh` with the engines mounted read-only, with the current `fastpipe/service/` folder
  mounted over the image's (the image was built with the older bridge and page) and readable by uid 10001:
  `/readyz` 200, an upload, a three-camera session with drawn video, and the page in a browser all worked. The
  image was not rebuilt with the current service files in it, and Docker's health state and Compose were not
  looked at for that build.
- **The image as the Dockerfile now builds it.** On 8 December 2026 the image was built on a Tesla T4 from the
  Dockerfile with `ffmpeg` and `enroll_photo.py` in it and the current pipeline and service code (`TENSORRT=host`,
  no error). `python3-psycopg` was then added as a layer on top, and in that image the service started with
  `FP_DB`, stored faces and loaded them, with EdgeFace-S and with ArcFace R50 (the entry script built the R50
  engine in about three minutes). `python3-psycopg` is in the Dockerfile since: that build was not run. Not tried
  in it: `POST /people`, Compose, Docker's health state.
- **Podman and the Quadlet file** in [supervision.md](supervision.md).

## Notes from the test machine

- **WSL was killed four times while building**, each time with a kernel panic ("fatal machine check"). The cause was
  on the Windows side: its C: drive was full, so Windows could not grow its paging file. Docker's work filled the
  Linux file cache, Windows ran out of memory to back the WSL machine, and WSL was stopped. The same panic is a
  [known WSL issue](https://github.com/microsoft/WSL/issues/13258) with the same remedy (let the paging file grow).
- **What got the build through without changing Windows:** drop the Linux file cache every 3 seconds during the
  build and the first start (`sync; echo 1 > /proc/sys/vm/drop_caches`), and compile with `JOBS=2`.
- **The container lost the GPU once and stayed up, unhealthy, for hours.** After a restart of WSL the container
  started and passed its checks; some time later `nvidia-smi` inside it failed with "GPU access blocked by the
  operating system", while it still worked in WSL itself. `/readyz` failed its `gpu` check 262 times in a row and
  Docker did not restart the container, as [supervision.md](supervision.md) describes. `docker restart fastpipe` brought it back
  (`healthy` after 18 seconds). The cause was not found.
- **WSL stops when nothing is attached to it.** The container only keeps running while a `wsl.exe` session is open
  or WSL is told to stay up. [supervision.md](supervision.md) has the settings.
