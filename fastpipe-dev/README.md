# fastpipe-dev

Everything around the pipeline that is not the pipeline: the camera page, measurements, evaluators and test scripts. The pipeline
itself is in [`../fastpipe/`](../fastpipe/README.md) and does not depend on anything here.

| Path | Content |
|---|---|
| `benchmarks/models/RESULTS.md` | Model comparison and the recogniser choice: accuracy, size, speed, thresholds, licences |
| `benchmarks/models/CANDIDATES.md` | Every model considered, with source and licence |
| `benchmarks/models/results/` | Raw result files behind the tables |
| `benchmarks/models/eval/` | The evaluators, with the batch files that ran them in `eval/run/` |
| `live/` | The camera service and its test page: IP cameras (RTSP) or browser video in; boxes, zones, names, a per-second presence summary and the IP cameras' video out. With a camera list it runs with nobody connected ([live/README.md](live/README.md)) |
| `live/API.md` | The service's endpoints and data formats, health probes included |
| `live/test/` | Test tools: a stand-in RTSP camera server, a stand-in for the pipeline (no GPU), runners for the pipeline and the service, tests of the service and of the presence summary |
| `tools/bench/` | Stress runs and profiling |
| `tools/check/` | Checks against a reference: embeddings, boxes, tracker, match scores |
| `tools/clips/` | Make the test clips with FFmpeg |
| `tools/int8/` | The 8-bit recogniser experiment |
| `tools/exp/` | Run one experiment on the remote GPU machine under a lock |

Every script is listed with its purpose in [tools/README.md](tools/README.md).

To run the pipeline and the bridge as a container with a health check, see
[`../fastpipe-deploy/`](../fastpipe-deploy/README.md).
