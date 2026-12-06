---
name: github-publishing
description: "How the local fastpipe folder is published to the user's public GitHub repo, and what must stay out"
metadata:
  type: project
---

The local working folder is not a git repository. The user's
code lives at the PUBLIC repo `patelchaitany/process_image` (default branch `main`). On 2026-11-25 the user asked to
"update the code base on GitHub"; I published the local `fastpipe/` and `fastpipe-dev/` folders under the same names in that repo on branch
`fastpipe-edgeface-s`, pull request https://github.com/patelchaitany/process_image/pull/2. The user then asked me to merge it; merged into `main` on 2026-11-26 (merge commit 501cc42). The branch `fastpipe-edgeface-s` still exists.

**Why:** the repo is public, and the local tree holds private machine details.

**How to apply:**
- Publish by cloning the repo to a temporary folder, copying `fastpipe/`, `fastpipe-dev/`, `docs/`, `terraform_draft/` (not `terraform.tfvars`, not `*.tfstate`, not `.terraform/`), the root `README.md` and `.gitignore`, and `.claude/` in (rsync), committing on a branch and
  opening a pull request. Do not push to `main` directly unless the user says so.
- Never publish: `fastpipe-dev/live/local.env` (laptop address and ssh user), `fastpipe-dev/live/laptop_known_hosts`,
  `fastpipe-dev/live/screenshot.jpg` (faces), the proposal PDF, or the rest of `benchmark-results/` (the big REPORT.md
  mentions the client-side laptop). `fastpipe-dev/.gitignore` already covers the first two.
- The repo root `.gitignore` ignores model files, pictures and clips by extension (since 2026-12-03).
- Model weight files are not committed (EdgeFace and InsightFace weights are non-commercial, YOLOv8n-face is AGPL).
  One exception: on 2026-12-06 the user asked for the detector file to be uploaded. It is
  `fastpipe-dev/models/det_r384.onnx` with the AGPL-3.0 text in `LICENSE` beside it, and the root `.gitignore`
  re-includes that one path. Do not add another model file unless the user asks for it by name.
- `benchmark-results/models` is now a symlink to `fastpipe-dev/benchmarks/models`.
