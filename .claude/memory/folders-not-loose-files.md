---
name: folders-not-loose-files
description: "User wants files grouped into purpose folders with an index, not many loose files in one folder"
metadata:
  type: feedback
---

On 2026-11-25, after seeing the fastpipe pull request with 25 loose scripts in `tools/` and loose result files, the
user asked (paraphrased from a hurried message): why this many files; have proper folders for the files so they can
be referred to later.

**Why:** a flat folder of many files is hard to navigate and to refer back to.

**How to apply:** when adding scripts, results or docs to this project, put them in a folder named for their purpose
and keep the index current. On the same day the user added a second rule: one main folder whose whole job is to hold
the pipeline, "no eval or nothing, just main code".

Present layout (local, laptop `E:\bench`, and the GitHub pull request):
- `fastpipe/` = main code only: `src/`, `CMakeLists.txt`, `setup/` (install, build, ONNX prep, engines), `README.md`,
  `ARCHITECTURE.md`. Never add benchmarks, evaluators, test scripts or the camera page here. On 2026-11-26 the user
  told me to move the camera page out of this folder as well.
- `fastpipe-dev/` = everything else: `live/` (camera page + bridge, helpers in `live/test/`),
  `benchmarks/models/{RESULTS.md,CANDIDATES.md,results/,eval/,eval/run/}` and
  `tools/{bench,check,clips,int8,exp}`; `fastpipe-dev/tools/README.md` lists every script.

- `fastpipe-deploy/` (added 2026-12-02) = running it as a service: `Dockerfile`, `docker-compose.yml`, `entrypoint.sh`,
  `healthcheck.py`, `host_tensorrt.sh`, `SUPERVISION.md` (alternatives to Kubernetes), `README.md` index (it says what
  has been tested). On 2026-12-03 the user chose to mount the host's TensorRT instead of putting it in the image
  (`TENSORRT=host`, the default; image 662 MB).
  The service's API doc is `fastpipe-dev/live/API.md`.
- `.claude/` (added 2026-12-02, at the user's request) = project knowledge for Claude, published with the repo:
  `CLAUDE.md` plus a cleaned copy of these notes in `.claude/memory/` (no home path, no session ids).

See [[github-publishing]]. My interpretation: this applies to anything I create here, not only to what is pushed to
GitHub; keeping `setup/` inside the main folder was my call (the pipeline cannot be built without it).
