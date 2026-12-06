---
name: folders-not-loose-files
description: "Product code is docs/, fastpipe/, and fastpipe-dev/. terraform_draft/ is the GCP Terraform exception (7 December 2026)."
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

Present layout (local, the GitHub repo; set on 2026-12-03, see below):
- `fastpipe/` = main code only: `src/`, `CMakeLists.txt`, `setup/` (install, build, ONNX prep, engines). Never add
  benchmarks, evaluators, test scripts, the camera page or documents here.
- `fastpipe-dev/` = everything else: `live/` (camera page + bridge, helpers in `live/test/`), `deploy/` (Docker
  files, health check; this was the top-level folder `fastpipe-deploy/` until 2026-12-03),
  `benchmarks/models/{results/,eval/,eval/run/}` and `tools/{bench,check,clips,int8,exp}`.
- `docs/` = every document: `pipeline.md`, `architecture.md`, `service.md`, `api.md`, `docker.md`, `supervision.md`,
  `model-results.md`, `model-candidates.md`, `tools.md`. The root `README.md` lists them and is the only document
  outside `docs/`.
- `.claude/` (added 2026-12-02, at the user's request) = project knowledge for Claude, published with the repo:
  `CLAUDE.md` plus a cleaned copy of these notes in `.claude/memory/` (no home path, no session ids).

On 2026-12-03 the user said the repo looked messy and asked for "only three folder": one for docs, one for main, one
for everything else, and to remove documentation that does not belong. Asked what to do with the original Triton
pipeline at the repo root, the user chose to remove it from `main` (with its sample face photos and clips, its build
diary and its root notes); it stays in git history up to commit `6738c76`. On the laptop the Docker files are now also at
`E:\bench\fastpipe-dev\deploy`; the old copy at `E:\bench\fastpipe-deploy` was left in place.

On 2026-12-06 the user asked for "what is working" to be moved to the fastpipe main code, and chose "service +
recorder": `fastpipe/service/` now holds `bridge.py`, `presence.py`, `faces.py` and `index.html`, and
`fastpipe/recorder/` holds `recorder.py`, `migrate.py`, `migrations/` and `requirements.txt`. Tests, start scripts,
Docker files and tools stay in `fastpipe-dev/`. So `fastpipe/` is the code that runs on site, not only the pipeline.

See [[github-publishing]]. My interpretation: this applies to anything I create here, not only to what is pushed to
GitHub; keeping `setup/` inside the main folder was my call (the pipeline cannot be built without it).

On 2026-12-07 the owner asked for `terraform_draft/` (previously a sibling of this repository) to live inside it, on
`fix/browser-clip-capture` only, so a pull request against upstream `main` can contain the GCP Terraform. The
operator steps are `terraform_draft/RUNBOOK.md` (`docs/gcp-runbook.md` only points there). `terraform.tfvars`, state, and `.terraform/` stay untracked. Do not add
further root folders.
