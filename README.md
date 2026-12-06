# process_image

Face detection and recognition for many CCTV cameras on one GPU. `fastpipe` keeps every frame on the GPU (C++17,
CUDA, TensorRT, one process). A small service in front of it takes IP cameras over RTSP or video from a browser and
returns a box, a track ID, a name and a zone for every face in every frame.

**Measured** on an RTX 3060 Laptop GPU (6 GB): 40 dense 720p cameras at 30 fps keep the GPU 35% busy, and 64 still
pass the one-second rule. **Tested with recorded clips only, never with a real camera.**

## Layout

| Folder | Content |
|---|---|
| [`fastpipe/`](fastpipe/) | The code that runs on site: the pipeline (`src/`, build file, `setup/`), the service and its camera page (`service/`), the recorder and database migrations (`recorder/`) |
| [`fastpipe-dev/`](fastpipe-dev/) | Everything else: the service's start scripts and tests (`live/`), the Docker files (`deploy/`), the detector's model file (`models/`), PostgreSQL for the recorder and its tests (`recorder/`), the model comparison (`benchmarks/`), measuring and checking scripts (`tools/`) |
| [`docs/`](docs/) | Every document |
| [`terraform_draft/`](terraform_draft/) | GCP Terraform for one GPU VM. `terraform.tfvars`, state, and `.terraform/` stay out of git |

## Documents

| Document | Content |
|---|---|
| [pipeline.md](docs/pipeline.md) | Build and run the pipeline; measured capacity; models and their licences |
| [system-architecture.html](docs/system-architecture.html) | The whole system in one drawing, and every component: why it is there, what it does, why it was built that way. Open it in a browser. Whoever changes the code updates it |
| [architecture.md](docs/architecture.md) | Design of the pipeline and its CUDA kernels |
| [service.md](docs/service.md) | The camera service and its test page: how to run it, settings, limits, what was measured |
| [api.md](docs/api.md) | The service's endpoints and data formats, health probes and stored faces included |
| [recorder.md](docs/recorder.md) | Keep who was where in PostgreSQL, and the faces the service knows: tables, views, roles, how to run it, limits |
| [docker.md](docs/docker.md) | Run the service in a container; what was and was not tested |
| [gcp-runbook.md](docs/gcp-runbook.md) | Points at [terraform_draft/RUNBOOK.md](terraform_draft/RUNBOOK.md): Spot GPU VM, container build, tear-down, and the failures from the December 2026 bring-up |
| [supervision.md](docs/supervision.md) | Ways to get an unhealthy container restarted, and monitoring |
| [model-results.md](docs/model-results.md) | Comparison of 17 detectors and 14 recognisers, and the recogniser choice |
| [model-candidates.md](docs/model-candidates.md) | Every model considered, with source and licence |
| [tools.md](docs/tools.md) | Every measuring and checking script, with its purpose |

## Licences

The detector's model file is in `fastpipe-dev/models/` with its licence; the recogniser files are not in this
repository. None of the weights can go into a commercial product as they are:
YOLOv8n-face is AGPL-3.0, EdgeFace is CC BY-NC-SA 4.0, and the InsightFace weights are for non-commercial research.
The table is in [model-results.md](docs/model-results.md#licences).

## Earlier code

The first pipeline in this repository (C++ with Triton Inference Server, a gRPC service and a Streamlit client), its
documents and its sample photos and clips were removed from `main` in December 2026. They are in the git history: the
last commit that holds them is `6738c76`.
