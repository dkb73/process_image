# fastpipe-deploy

Runs the face-recognition service in a container: the `fastpipe` pipeline with `bridge.py` in front of it, on one
NVIDIA GPU, with a health check.

**Status: the image has not been built and nothing here has run on a GPU.** The GPU machine was not reachable when
this was written. The health probes, the entrypoint and the health-check script were run on a Mac against stand-ins.
The exact list is under [Tested and not tested](#tested-and-not-tested).

## Files

| File | Purpose |
|---|---|
| `Dockerfile` | Two stages. The build stage compiles `fastpipe`. The runtime stage holds what is needed to run it and the bridge |
| `Dockerfile.dockerignore` | What is sent to the builder: only the files the Dockerfile copies |
| `docker-compose.yml` | GPU access, port, volumes, restart policy and health check |
| `entrypoint.sh` | Runs when the container starts: builds missing engines, then starts the bridge |
| `healthcheck.py` | The container's health check: asks `/readyz` and prints what failed |
| `.gitignore` | Keeps your own `.env` out of git |
| `SUPERVISION.md` | What to run the container under so that it is restarted when it is unhealthy, and how to monitor it |
| `README.md` | This page |

The code it packages stays where it is: the pipeline in [`../fastpipe/`](../fastpipe/README.md), the bridge and its
page in [`../fastpipe-dev/live/`](../fastpipe-dev/live/README.md).

## What the host needs

- An x86-64 Linux machine with an NVIDIA GPU of the RTX 30 series or newer. `fastpipe` is compiled for compute
  capability 8.6 (`CMAKE_CUDA_ARCHITECTURES 86`), so it does not run on older GPUs.
- An NVIDIA driver that supports CUDA 12.6.
- Docker Engine with the Compose plugin, and the NVIDIA Container Toolkit.
- The ONNX model files in one folder: `det_r384.onnx` and the recogniser's file (`rec_edgeface_s.onnx` for the
  default). They are not in this repository. [`../fastpipe/README.md`](../fastpipe/README.md) says where they come
  from and what their licences allow.
- About 20 GB of free disk for the build. The finished image is about 4 to 5 GB, most of it TensorRT. Both figures are
  estimates from package sizes, not measurements.

## Build and run

Run these in the project root. The build context is the project root.

```bash
export FP_MODELS_DIR=/path/to/onnx            # the folder with the ONNX files
docker compose -f fastpipe-deploy/docker-compose.yml up -d --build
docker compose -f fastpipe-deploy/docker-compose.yml logs -f          # watch the first start
```

Then open `http://localhost:8765` on the GPU machine. From another machine, see [Reaching the page](#reaching-the-page).

Without Compose:

```bash
docker build -f fastpipe-deploy/Dockerfile -t fastpipe:local .
docker run -d --name fastpipe --gpus all --restart unless-stopped \
  -p 127.0.0.1:8765:8765 -v /path/to/onnx:/models:ro -v fastpipe_engines:/opt/fastpipe/engines fastpipe:local
```

### The first start builds the engines

A TensorRT engine only works on the GPU model and the TensorRT version it was built with. So the image holds no
engines. `entrypoint.sh` builds the two the service uses (detector and recogniser) with
`fastpipe/setup/build_engines.sh` and stores them in the `engines` volume.

- This takes minutes. How many has not been measured in a container.
- **Nothing listens on the port until the build is done.** The health check allows 15 minutes for it
  (`start_period`). Raise that if your build takes longer.
- Later starts find the engines in the volume and start the bridge at once.
- If the build cannot be done (no GPU, no ONNX file, volume not writable), the log says why. The bridge still starts,
  and `/readyz` answers 503 and names the missing file.

**After you change the GPU or the TensorRT version of the image, delete the engines.** Old engines are still files,
so `/readyz` cannot tell that they no longer load. `docker compose -f fastpipe-deploy/docker-compose.yml down`, then
`docker volume rm fastpipe_engines`, then start again. `FP_SELFCHECK=1` catches this case at start-up.

### Settings

Set these in the shell or in a `.env` file beside `docker-compose.yml`.

| Variable | Default | Meaning |
|---|---|---|
| `FP_MODELS_DIR` | none, required | Host folder with the ONNX files, mounted read-only at `/models` |
| `FP_REC` | `rec_edgeface_s_fp16.plan` | Recogniser engine. The engine is built from the ONNX file of the same name: `rec_r50_fp16.plan` from `rec_r50.onnx`, `rec_r50_int8.plan` from `rec_r50_int8.onnx` |
| `FP_PUBLISH` | `127.0.0.1:8765` | Host address and port the service is published on |
| `FP_SELFCHECK` | `0` | `1`: load both engines once at start-up before reporting ready. Not tested on a GPU |

The bridge reads more variables (timings of the readiness rules, folders). They are listed in
[`../fastpipe-dev/live/README.md`](../fastpipe-dev/live/README.md) and can be added under `environment:`.

## Health probes

Both are plain `GET` requests on the service port and need no login.

| Probe | Answers | Use it for |
|---|---|---|
| `/healthz` | 200 whenever the bridge can answer. It checks nothing else and makes no GPU call | Liveness: is the process there |
| `/readyz` | 200 when the service can run a session, else 503. The JSON body lists every check | Readiness, and the container's health check |

`/readyz` fails when any of these is true:

- the `fastpipe` binary, the detector engine, the recogniser engine or its `.thr` threshold file is missing;
- `nvidia-smi` lists no GPU, or does not answer within 5 seconds (one answer is reused for 10 seconds);
- a session is open and `fastpipe` has exited on its own, has not reported ready within 60 seconds, or has returned
  no result while frames kept going in for more than 10 seconds;
- `FP_SELFCHECK=1` and the start-up engine load is still running or has failed.

A session that is open but receives no frames is ready. The body format, every field and the exact rules are in
[`../fastpipe-dev/live/README.md`](../fastpipe-dev/live/README.md#health-probes).

```bash
curl -s http://localhost:8765/healthz
curl -s http://localhost:8765/readyz
docker inspect --format '{{json .State.Health}}' fastpipe-fastpipe-1      # the last health-check results and reasons
```

What the probes do not show: that CUDA, TensorRT and NVDEC work. `nvidia-smi` only shows that the driver answers.
The first real proof is a session that reports ready and returns results, or `FP_SELFCHECK=1` for the engines.

## What restarts on what

With this Compose file and nothing else:

| Event | What happens |
|---|---|
| The bridge exits or is killed | The container exits. Docker starts it again (`restart: unless-stopped`). The engines are in the volume, so it is back in seconds |
| The machine reboots, or the Docker daemon restarts | The container starts again, unless you had stopped it by hand |
| `fastpipe` crashes during a session | The container keeps running. The page receives `{"event":"stopped","code":...}`. `/readyz` answers 503 until that page stops, starts again or disconnects. The next `start` launches a new `fastpipe` |
| `/readyz` answers 503 three times in a row (about 90 seconds) | Docker marks the container `unhealthy`. **Docker does not restart it.** |
| The GPU disappears from the container | `/readyz` fails on the `gpu` check and the container becomes `unhealthy`. It stays that way until someone restarts it |
| `docker compose stop` or `down` | The bridge gets SIGTERM and exits at once. A running `fastpipe` ends with it. The container stays stopped |

Docker's restart policy acts on a process exit, not on health. To have an unhealthy container restarted, and to be
told about it, see [SUPERVISION.md](SUPERVISION.md).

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

## How the image is put together

- **Base images:** `nvidia/cuda:12.6.3-devel-ubuntu24.04` to build, `nvidia/cuda:12.6.3-base-ubuntu24.04` to run. This
  is the Ubuntu and CUDA version the pipeline was measured on.
- **TensorRT:** 10.16.1.11 from NVIDIA's apt repository, the version `fastpipe/setup/wsl_trt_install.sh` installs.
- **FFmpeg:** 6.1 from Ubuntu's packages. It finds the NVIDIA decoder (NVDEC) at run time through `libnvcuvid`, which
  the NVIDIA Container Toolkit adds to the container only when the `video` capability is asked for. The image and
  the Compose file set `NVIDIA_DRIVER_CAPABILITIES=compute,utility,video`. The `nvidia/cuda` images leave `video` out.
- **In the runtime image:** the CUDA runtime library, the TensorRT libraries, `trtexec` (needed to build engines on
  the target GPU), FFmpeg's libraries, Python for the bridge, `tini`, the `fastpipe` binary, `build_engines.sh`,
  `bridge.py` and `index.html`. No compiler, no headers, no models, no engines.
- **User:** the service runs as `fastpipe` (uid 10001), not root. A bind-mounted engines folder must be writable by
  that uid; the named volume in the Compose file already is.
- **Build arguments:** `CUDA_VERSION`, `UBUNTU_VERSION`, `TRT_VERSION`, and `RUNTIME_FLAVOR` (`base`; use `runtime`
  if the build stops with "libraries missing").

`Dockerfile.dockerignore` is named that way on purpose. The build context is the project root, and BuildKit reads
`<Dockerfile>.dockerignore` beside the Dockerfile before any `.dockerignore` in the context root. So no file has to
be added to the project root.

## Tested and not tested

Run on a Mac, without a GPU:

- `bridge.py` with the new probes, against a stand-in for `fastpipe`: nothing missing, engine file missing, threshold
  file missing, binary not executable, no `nvidia-smi`, `nvidia-smi` failing, `nvidia-smi` hanging, session running,
  `fastpipe` killed during a session, `fastpipe` not answering, `fastpipe` never ready, input paused and resumed,
  and the start-up self-check passing and failing.
- `entrypoint.sh` with stand-ins for `nvidia-smi` and `trtexec`: no GPU, build fails, build works, second start,
  another recogniser, no ONNX file, `.thr` file gone, engines folder not writable.
- `healthcheck.py` against the bridge: exit code 0 on 200, exit code 1 with the reasons on 503.
- `docker compose config` accepts `docker-compose.yml`.
- `fastpipe/setup/build_engines.sh` with `MODELS` and `ENGINES` set, with a stand-in `trtexec`.

Not run, so not known to work:

- **The image build.** `docker build` was never run. `docker build --check` was not run either, because no Docker
  daemon was running. Open points: the apt pin that selects the TensorRT version; linking against `libnvinfer.so.10`
  through a hand-made link instead of installing `libnvinfer-dev`; whether the `base` image has every library
  TensorRT wants at run time. The Dockerfile stops the build if `ldd` finds a library missing.
- **`Dockerfile.dockerignore`.** The patterns were not checked against a real build.
- **`fastpipe` on a GPU inside a container.** Not run.
- **NVDEC inside a container.** Not run. It depends on the toolkit adding `libnvcuvid` (the `video` capability).
  Under WSL2 the library comes from the Windows driver folder; whether the toolkit passes it into a container there
  is not known.
- **The engine build in the entrypoint.** Not run with the real `trtexec`. Its duration is not measured, so the
  15-minute `start_period` is a guess. `build_engines.sh` reads the ArcFace R50 input name with the Python `onnx`
  package and falls back to `input.1` without it; the image has no `onnx` package, so it always falls back.
- **`FP_SELFCHECK=1`.** Run only against the stand-in. It starts `fastpipe --live` with a camera pipe that nobody
  writes to, waits for `ready`, then sends `Q`. This exact sequence has not run on a GPU.
- **Listening on `0.0.0.0`.** `FP_HOST` was run with `localhost` only.
- **The restart behaviour in the table above.** It is what Docker documents, not something observed here.
- **Readiness timings.** The 60-second start grace and the 10-second stall limit come from the documented start time
  of about 6 seconds, not from a measurement in a container.
