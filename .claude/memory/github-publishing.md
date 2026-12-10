---
name: github-publishing
description: "The project folder is a git clone of the user's public GitHub repo (since 2026-12-07); how to publish from it and what must stay out"
metadata:
  type: project
---

The project folder on the owner's Mac is a git repository since 2026-12-07: the owner asked for it. Its `origin` is
the PUBLIC repo `patelchaitany/process_image` (default branch `main`). Before that date the folder was a plain
folder and changes were published through a temporary clone; that way is retired.

**Why:** the owner wants the folder itself to be the git project, so that the folder and GitHub cannot drift apart.
The repo is public, and the folder also holds private files.

**How to apply:**
- Publish from the folder: make a branch, commit, push the branch, open a pull request. Do not push to `main` and
  do not merge unless the owner says so.
- Look at `git status -sb` first. Other sessions work in the same folder, so the checked-out branch can be another
  session's open pull request. Do not switch branches or commit onto such a branch for unrelated work; use
  `git worktree add` from `origin/main` instead.
- Private files stay out through two lists: the repo's `.gitignore` files (model files, pictures, clips, `.env`,
  `fastpipe-dev/live/local.env`, `laptop_known_hosts`, `screenshot.jpg`) and the local `.git/info/exclude`
  (`/benchmark-results/`, root `*.pdf` and `*.whl`, `.DS_Store`, `.claude/launch.json`,
  `.claude/settings.local.json`). `.git/info/exclude` is not published: a fresh clone on another machine has to
  write it again. Never use `git add -f`, and read the staged file list before every commit.
- Never publish: `fastpipe-dev/live/local.env` (laptop address and ssh user), `fastpipe-dev/live/laptop_known_hosts`,
  `fastpipe-dev/live/screenshot.jpg` (faces), the proposal PDF and the camera datasheets in the root, or
  `benchmark-results/` (the big REPORT.md mentions the client-side laptop).
- Model weight files are not committed (EdgeFace and InsightFace weights are non-commercial, YOLOv8n-face is AGPL).
  One exception: on 2026-12-06 the owner asked for the detector file to be uploaded. It is
  `fastpipe-dev/models/det_r384.onnx` with the AGPL-3.0 text in `LICENSE` beside it, and the root `.gitignore`
  re-includes that one path. Do not add another model file unless the owner asks for it by name.
