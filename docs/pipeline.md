# The pipeline (`fastpipe/`)

A multi-camera face pipeline that keeps every frame on the GPU: C++17, CUDA and TensorRT, one process. It is built
to run as many cameras as possible on one GPU at a bounded delay.

Per batch of frames, one CUDA graph runs: NVDEC decode → detect (YOLOv8n-face, 640×384) → track (Kalman, on the GPU)
→ zone lookup → recognise (EdgeFace-S) → gallery match. Out come boxes, track IDs, names and zones for every frame.
For a camera somebody watches, a copy of every frame also gets its boxes drawn in and is encoded again on the GPU
(NVENC), so a viewer only plays video. Design and kernel details: [architecture.md](architecture.md).

## Measured

RTX 3060 Laptop GPU (6 GB), WSL2, CUDA 12.6, TensorRT 10.16. Cameras are 720p at 30 fps showing a dense scene (about
51 faces per frame); detection runs on 10 frames per second and the tracker fills the rest. A camera-second is done
when every box, ID and name for its 30 frames is delivered; the rule is 95% of camera-seconds done within 1 s.

| Recogniser | Cameras | Seconds done within 1 s | p95 delay | GPU busy |
|---|---|---|---|---|
| EdgeFace-S (default) | 40 | 100% | 0.04 s | 35% |
| EdgeFace-S | 48 | 100% | 0.05 s | 40% |
| EdgeFace-S | 64 | 99.9% | 0.48 s | 51% |
| ArcFace R50 | 40 | 95.2% | 1.00 s | 94% |

EdgeFace-S buys the headroom and costs matching quality: at the same false-match rate it re-matches the same face less
often than ArcFace R50. The numbers, the comparison of 17 detectors and 14 recognisers on labelled test sets, and the
licences are in [model-results.md](model-results.md).

## Layout

`fastpipe/` holds the code that runs on site: the pipeline, the service in front of it and the recorder.

| Path | Content |
|---|---|
| `fastpipe/src/` | The pipeline: decoder, CUDA kernels, GPU tracker, TensorRT wrapper, scheduler, and the step that draws boxes into the video and encodes it (`annotate.cpp`) |
| `fastpipe/CMakeLists.txt` | Build file |
| `fastpipe/setup/` | Install TensorRT, build the pipeline, prepare ONNX files, build engines and thresholds |
| `fastpipe/service/` | The service and its camera page: `bridge.py`, `presence.py`, `faces.py`, `enroll_photo.py` (each with its parts in a `<name>_parts/` folder), `index.html` ([service.md](service.md)) |
| `fastpipe/recorder/` | The recorder and the database migrations ([recorder.md](recorder.md)) |

Everything else is in `fastpipe-dev/`: the service's start scripts and tests ([service.md](service.md)), the Docker
files ([docker.md](docker.md)), the model comparison ([model-results.md](model-results.md)) and every measuring
or checking script ([tools.md](tools.md)).

## Build and run

Linux or WSL2 with CUDA 12.x, TensorRT 10.x, CMake 3.22 or newer and the FFmpeg development packages, version 4.4
or 6 (`setup/wsl_trt_install.sh` installs TensorRT on Ubuntu 24.04). The build covers the RTX 30 series and the
Tesla T4 (`CMAKE_CUDA_ARCHITECTURES 75;86`).
Run these in `fastpipe/`:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
setup/build_engines.sh        # TensorRT FP16 engines and each recogniser's match thresholds
build/fastpipe --det engines/det_r384_fp16.plan --rec engines/rec_edgeface_s_fp16.plan --counts 16,32,40
```

With `--live` it runs as the back end of a service: video comes in through one named pipe per camera, straight
from IP cameras over RTSP (H.264 or H.265, each at its own size), or from a video file on the machine (played at
its own frame rate, in a loop), and results go out as one JSON line per frame.
With `--live-video <dir>` it also hands video back when asked to, in files in which every frame carries the number
of its result line. `V <cam> 2` on its input gives any camera's video with the boxes, track numbers, names and zone
outlines drawn into the picture, encoded again as H.264 by the GPU's encoder, in files of about 0.2 seconds; the
build then needs an FFmpeg with `h264_nvenc` and the driver's `libnvidia-encode.so.1`. `V <cam> 1` gives an IP
camera's video as the camera encoded it, in files of about one second, at no cost to the GPU. What drawn video
costs is [measured below](#video-with-the-boxes-drawn-before-and-after). 16, 32 and 48 RTSP cameras at 720p 30 fps kept
every frame on the test GPU; 64 lost about a fifth. No real IP camera was tested, only a stand-in RTSP server. The
service and those measurements are in [service.md](service.md), its API in [api.md](api.md); the
interface itself is section 12 of [architecture.md](architecture.md).

The scripts in `fastpipe/setup/` carry the paths of the machine they were written on (`E:\bench` on Windows, `/root/fastpipe`
in WSL); change them for yours.

## On a Tesla T4 in the cloud

A Tesla T4 carries 32 cameras: 32 stand-in IP cameras at 720p 30 fps each got 29.8 results a second, with the GPU
84% busy. Run once, on 3 December 2026, on a Google Cloud spot instance (4 vCPUs, 15 GB RAM, Ubuntu 22.04 Deep
Learning image, CUDA 12.9, driver 580.178, TensorRT 10.16, FFmpeg 4.4), without Docker, through the service.

| Cameras, 30 s each | Results a second per camera | GPU busy | Video decoder | GPU memory | CPU busy |
|---|---|---|---|---|---|
| 2 (H.264 and H.265), with zones, video back and a named face | 29.8 | 13% | 3% | 1.1 GB | 11% |
| 16 (H.264) | 29.8 to 29.9 | 37% | 19% | 2.0 GB | 28% |
| 32 (H.264) | 29.8 to 29.9 | 84%, at most 97% | 30% | 3.1 GB | 54% |

The compile took 34 seconds on one vCPU. `trtexec` built the recogniser engine in 2 minutes and the detector
engine in 6, and the service's self-check loaded both in 11 seconds.

What that machine needed:

- **The build for its GPU.** The build file named only the RTX 30 series (`86`); a T4 is `75`. Both are in it now.
- **CMake 3.22 and FFmpeg 4.4**, which Ubuntu 22.04 ships. The build file asked for CMake 3.24, and `decoder.cpp`
  was written for FFmpeg 6: under FFmpeg 4 the RTSP socket timeout has another name (`stimeout`; `timeout` there
  means "wait for the camera to connect"). Both are handled now.
- **TensorRT 10.16** from NVIDIA's `ubuntu2204` apt repository, pinned so that nothing else comes from it:
  `libnvinfer10 libnvinfer-headers-dev libnvinfer-safe-headers-dev libnvinfer-plugin10 libnvonnxparsers10
  libnvinfer-bin`, and a link `libnvinfer.so` to `libnvinfer.so.10`.
- **The driver's video decode library.** The image's driver came without `libnvcuvid.so.1`. Until the package
  `libnvidia-decode-580-server` was installed, at exactly the driver's version, the H.264 camera stayed offline
  ("the GPU decoder does not accept this h264 stream"). The H.265 camera gave results even so, with the GPU's
  decoder idle and fewer faces than afterwards; how those frames were decoded was not looked into.

On 6 December 2026 the same kind of instance ran the stored faces (`FP_DB`): the pipeline hands a named face to
the service, takes it back at its next start, and names the person with the camera's first result
([service.md](service.md#ip-cameras-what-was-measured)). `libnvidia-decode-580-server` at the driver's version
was no longer in the apt repository by then; the package file came from Launchpad.

**Not tested there:** the camera page, a real camera, more than 32 cameras, and any run longer
than two minutes. The laptop's build was not repeated after the build-file change, nor after the stored-faces
change, nor after the drawn-video change below.

## Video with the boxes drawn: before and after

Drawing the boxes into the video does not slow detection or recognition: with all 32 cameras watched, every camera
still got 29.9 results a second. It costs the GPU's encoder (about 3% of it per watched 720p camera), about 66 MiB
of GPU memory and 1 to 2% of a CPU core per watched camera, and nothing for a camera nobody watches. A drawn
frame reaches the reader about 0.26 s after it arrived, against 1.0 s for the camera's own video, which goes out
in one-second pieces.

Measured on 7 December 2026 on a Tesla T4 (Google Cloud spot instance, 8 vCPUs, 29 GB RAM), the pipeline alone
(`fastpipe-dev/live/test/live_run.py`) in a container of the image built by `fastpipe-dev/deploy/Dockerfile`.
Cameras are stand-in IP cameras at 720p 30 fps showing the dense clip; each run is 40 seconds. "Before" is the
code without this change, built the same way. GPU figures are averages from 10 to 40 seconds after the first
frame. GPU memory includes an idle service on the same GPU, the same in every row.

| Code | Cameras | Video out | Results a second per camera | GPU busy | Video decoder | Video encoder | GPU memory | `fastpipe` CPU (100% = one core) | Age of a frame when its piece is read |
|---|---|---|---|---|---|---|---|---|---|
| before | 8 | none | 29.9 | 32% | 16% | 0 | 1,215 MiB | 57% | |
| before | 8 | camera's own, all 8 | 29.9 | 32% | 16% | 0 | 1,213 MiB | 58% | |
| after | 8 | none | 29.9 | 31% | 16% | 0 | 1,211 MiB | 57% | |
| after | 8 | camera's own, all 8 | 29.9 | 31% | 16% | 0 | 1,213 MiB | 58% | 1.04 s |
| after | 8 | drawn, all 8 | 29.9 | 32% | 17% | 29% | 1,748 MiB | 69% | 0.26 s |
| before | 16 | none | 29.9 | 35% | 33% | 0 | 1,459 MiB | 76% | |
| before | 16 | camera's own, all 16 | 29.9 | 35% | 32% | 0 | 1,451 MiB | 76% | |
| after | 16 | none | 29.9 | 35% | 29% | 0 | 1,449 MiB | 75% | |
| after | 16 | camera's own, all 16 | 29.9 | 35% | 29% | 0 | 1,457 MiB | 77% | 1.02 s |
| after | 16 | drawn, 1 watched | 29.9 | 36% | 29% | 3% | 1,525 MiB | 77% | 0.25 s |
| after | 16 | drawn, 4 watched | 29.9 | 35% | 29% | 12% | 1,686 MiB | 80% | 0.25 s |
| after | 16 | drawn, all 16 | 29.9 | 34% | 26% | 45% | 2,518 MiB | 96% | 0.26 s |
| before | 32 | none | 29.9 | 49% | 39% | 0 | 1,959 MiB | 119% | |
| before | 32 | camera's own, all 32 | 29.9 | 51% | 40% | 0 | 1,961 MiB | 124% | |
| after | 32 | none | 29.9 | 50% | 40% | 0 | 1,955 MiB | 119% | |
| after | 32 | camera's own, all 32 | 29.8 | 57% | 40% | 0 | 1,947 MiB | 130% | 1.03 s |
| after | 32 | drawn, 4 watched | 29.9 | 51% | 41% | 9% | 2,218 MiB | 128% | 0.27 s |
| after | 32 | drawn, 24 watched | 29.9 | 53% | 44% | 57% | 3,551 MiB | 163% | 0.27 s |
| after | 32 | drawn, all 32 | 29.9 | 55% | 44% | 77%, at most 86% | 4,073 MiB | 186% | 0.27 s |

How to read it:

- **"GPU busy" cannot show a difference under about 8 points here.** Eight more runs at 32 cameras, old and new
  code in turn, gave 46% to 55% for the old code and 47% to 58% for the new, with and without the camera's own
  video. So the 57% in the table is not a slowdown of the camera's own video. The encoder and decoder have their
  own counters, and those repeat within a few points.
- **Drawn video is smaller on the wire** than what the stand-in cameras send: 2.1 Mbit/s per camera against
  3.5 Mbit/s. It is encoded a second time, so the picture is a little softer; how much was not measured.
- **The video starts late and with holes when many start at once.** With 32 cameras asked for in the same moment,
  a camera's first drawn piece came 0.5 to 2.6 seconds after its first result, and 24 to 115 of its frames
  (75 on average) were left out of the video in those first seconds, while the 32 encoder sessions opened. After
  that none were: a run of 120 seconds lost the same number as a run of 40. `fastpipe` says so once per camera on
  its error output ("frames left out of the video with boxes"). Results are not affected.
- **Checked in the output.** One camera's drawn video, decoded again with FFmpeg: 1280x720 H.264 Main, no
  B-frames, a key frame every 30 frames, every frame carrying the number of a result line, boxes, track numbers,
  "Unknown" tags and zone outlines in the picture. The same for a pushed camera and for two video files as
  cameras (2560x1440 at 23.98 fps with B-frames in the file; 700x394, 14 seconds long, which ran on past its end
  for 30 seconds with the frame numbers carrying on).

- **Through the service, and in a browser.** The same image with its own entry script and the current
  `fastpipe/service/` mounted over the image's: one session with three cameras (a stand-in IP camera, a 2560x1440 clip on the service, an uploaded 700x394 file), drawn video for all three for 30 seconds.
  29.8, 23.8 and 29.8 results a second (the clip is 23.98 fps), every video frame carrying the number of a result
  the client had received, the first piece 0.8 to 1.2 seconds after `video`. After two named zones and one
  `enroll`, the picture read `#241 E1001 - Gate`. The upload was gone after `stop`. Then the page, in Chrome on a
  Mac through an ssh tunnel: an IP camera and the clip side by side played with the boxes in the picture, 30 and
  24 pictures a second; a frame was shown 0.3 seconds after it reached the browser (median over 60 seconds, 95%
  within 0.5 s, no gap over 0.2 s); a click on a face opened the name box for the track drawn at that spot, three
  times of three; a name and a zone made in the page appeared in the picture within a second; after 22 seconds
  in a background tab the picture was live again in about 2.5 seconds.

**Not tested:** more than 32 watched cameras, so where the encoder runs out is not known; more than three cameras
through the service with drawn video, and more than one viewer; H.265 cameras with drawn video; how the picture
compares with the camera's own; the laptop's RTX 3060, where the driver limits how many encoder sessions may be
open at once; a browser other than Chrome on a Mac; a run longer than two minutes.

**Seen on the way, not looked into:** the code before this change ended with a segmentation fault about a second
after the quit command in 2 of its 10 runs here (once with the camera's own video, once with none). The 24 runs
of the new code all ended cleanly, which does not show that the fault is gone.

## Models

One model file is in this repository: the detector, `fastpipe-dev/models/det_r384.onnx` (12.2 MB, AGPL-3.0, the
licence text is beside it). The recogniser files are not here: [model-candidates.md](model-candidates.md) lists
where each comes from, and `fastpipe/setup/prep_onnx.py` prepares the ONNX files the engines are built from.
`build_engines.sh` reads all of them from one folder (`MODELS=`), so copy the detector file to the folder that
holds the recogniser's.

The detector file is the lindevs release 1.0.1 with the graph changed and the weights untouched: dynamic batch,
the anchor grid regenerated for 640×384, the final Transpose removed (output `[N, 5, 5040]`). The script that
regenerated the anchor grid is not in this repository. **Not tested:** an engine built from a fresh clone of this
repository. The file's size, input and output were checked; it was not compared with the copy on the test
machine, which was switched off.

| Role | Default | Other engines |
|---|---|---|
| Detector | YOLOv8n-face (lindevs), 640×384 | |
| Recogniser | EdgeFace-S | ArcFace R50, EdgeFace-Base, MobileFaceNet (`--rec engines/rec_r50_fp16.plan`) |

Each recogniser engine has a `.thr` file with its own match thresholds, because cosine scores are not comparable
between models.

**Licences.** The YOLOv8n-face weights are AGPL-3.0 (trained with Ultralytics). The EdgeFace weights are CC BY-NC-SA
4.0 and the InsightFace weights (ArcFace R50, MobileFaceNet) are for non-commercial research. None of these can go
into a commercial product as they are; see the licence table in the results.
