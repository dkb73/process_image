# The pipeline (`fastpipe/`)

A multi-camera face pipeline that keeps every frame on the GPU: C++17, CUDA and TensorRT, one process. It is built
to run as many cameras as possible on one GPU at a bounded delay.

Per batch of frames, one CUDA graph runs: NVDEC decode → detect (YOLOv8n-face, 640×384) → track (Kalman, on the GPU)
→ zone lookup → recognise (EdgeFace-S) → gallery match. Out come boxes, track IDs, names and zones for every frame.
Design and kernel details: [architecture.md](architecture.md).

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

`fastpipe/` holds the pipeline and what it needs to run, nothing else.

| Path | Content |
|---|---|
| `fastpipe/src/` | The pipeline: decoder, CUDA kernels, GPU tracker, TensorRT wrapper, scheduler |
| `fastpipe/CMakeLists.txt` | Build file |
| `fastpipe/setup/` | Install TensorRT, build the pipeline, prepare ONNX files, build engines and thresholds |

Everything else is in `fastpipe-dev/`: the service and its camera page ([service.md](service.md)), the Docker
files ([docker.md](docker.md)), the model comparison ([model-results.md](model-results.md)) and every measuring
or checking script ([tools.md](tools.md)).

## Build and run

Linux or WSL2 with CUDA 12.x, TensorRT 10.x and the FFmpeg 6 development packages (`setup/wsl_trt_install.sh`).
Run these in `fastpipe/`:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
setup/build_engines.sh        # TensorRT FP16 engines and each recogniser's match thresholds
build/fastpipe --det engines/det_r384_fp16.plan --rec engines/rec_edgeface_s_fp16.plan --counts 16,32,40
```

With `--live` it runs as the back end of a service: video comes in through one named pipe per camera or straight
from IP cameras over RTSP (H.264 or H.265, each at its own size), and results go out as one JSON line per frame.
With `--live-video <dir>` it also hands an IP camera's video back when asked to (`V <cam> 1` on its input), as the
camera encoded it, in files of about one second in which every frame carries the number of its result line. 16, 32 and 48 RTSP cameras at 720p 30 fps kept
every frame on the test GPU; 64 lost about a fifth. No real IP camera was tested, only a stand-in RTSP server. The
service and those measurements are in [service.md](service.md), its API in [api.md](api.md); the
interface itself is section 12 of [architecture.md](architecture.md).

The scripts in `fastpipe/setup/` carry the paths of the machine they were written on (`E:\bench` on Windows, `/root/fastpipe`
in WSL); change them for yours.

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
