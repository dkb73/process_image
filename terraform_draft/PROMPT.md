# Agent prompt: GCP Terraform for fastpipe

This file is the original brief. The stack now lives in this repository under `terraform_draft/`.
Follow [RUNBOOK.md](RUNBOOK.md), not the paths in the brief below.

What changed after the brief was written:

- The container files are `fastpipe-dev/deploy/`, not `process_image/fastpipe-deploy/`.
- Service and API docs are `docs/service.md` and `docs/api.md`. The pipeline docs are `docs/pipeline.md` and `docs/architecture.md`.
- `fastpipe/CMakeLists.txt` builds compute 7.5 and 8.6, so the default VM is a T4. The brief below still says T4 is wrong; that was true only before that build change.
- `terraform_101/` is a local sketch beside this clone. It is not in the repository.

Copy everything below the line into a new chat only if you are re-authoring Terraform and you have read the runbook first.

---

## Task

Write **minimal, neat Terraform** under `terraform_draft/` (create a `terraform/` subfolder) to run the **fastpipe** face pipeline on **Google Cloud Platform**.

**Yes, I mean fastpipe** — the GPU-resident C++/CUDA/TensorRT path with `bridge.py` and the WebSocket service on port **8765**, packaged as in **`fastpipe-dev/deploy/`**. This is **not** the Triton + `process_image` / `video_analytics_service` stack.

Goals:

1. **Safely bring the stack up** — one GPU VM (or the smallest set of GCP resources that still matches how we deploy), bootstrap so Docker + NVIDIA Container Toolkit work, room for ONNX models and TensorRT on disk, and a clear path to run the `fastpipe:local` container (build on VM or document image pull; prefer what keeps Terraform small).
2. **Full teardown** — `terraform destroy` must leave **no hanging billable resources**: VM, GPUs, disks, static IPs, firewall rules, forwarding rules, service accounts / IAM bindings you create, and any GCS buckets or Artifact Registry repos if you add them. Use explicit dependencies; avoid `count`/`for_each` sprawl unless it helps destroy order. Do **not** rely on manual cleanup after destroy.

Keep the HCL **small and readable**. No module library unless a single child module genuinely clarifies destroy boundaries (e.g. optional `prevent_destroy` only where documented and off by default).

## Read first (repo)

| What | Path |
|------|------|
| fastpipe deploy contract (Docker, env, volumes, health) | `fastpipe-dev/deploy/` (`docker-compose.yml`, `Dockerfile`, `entrypoint.sh`), `docs/docker.md` |
| Service API / probes | `docs/service.md`, `docs/api.md` |
| Pipeline overview | `docs/pipeline.md`, `docs/architecture.md` |
| Prior GCP VM + bootstrap (Triton phase 1 — **reuse patterns, do not copy Triton ports/firewall blindly**) | `terraform_101/terraform/` (`main.tf`, `variables.tf`, `startup.sh.tpl`) |

## Hard technical constraints (do not ignore)

1. **GPU architecture:** `fastpipe/CMakeLists.txt` builds **CUDA compute 7.5 and 8.6** (`CMAKE_CUDA_ARCHITECTURES 75;86`). A T4 (7.5) and an L4 (8.6) both match. Do not assume the image build overrides that.
2. **TensorRT:** Default image mode is `TENSORRT=host` — host must provide TensorRT 10 under a mount (`host_tensorrt.sh`, `/opt/tensorrt`). Plan disk layout and startup steps; bundled TensorRT is optional via build-arg but increases image size.
3. **Models:** `det_r384.onnx` is in git at `fastpipe-dev/models/`. The recogniser ONNX is **not**. Terraform should **not** bake secrets or model bytes into state. The operator script copies the detector from the repo and downloads the recogniser onto the data disk.
4. **Security:** The bridge has **no authentication**. Do **not** expose `8765` on `0.0.0.0` without stating the risk. Prefer SSH tunnel / IAP + localhost publish (`FP_PUBLISH=127.0.0.1:8765` as in compose). SSH firewall should not default to `0.0.0.0/0` without a variable and a scary default comment.
5. **First start:** Engine build can take **~5–15+ minutes**; health `start_period` is **15m** in compose. Bootstrap/health expectations should match.
6. **Engines volume:** Named Docker volume `engines` (or equivalent path on persistent disk). On destroy, VM goes away; if engines live only on the boot disk, that is fine. If you use a **separate persistent disk**, it must be **destroyed with the stack** unless you add an opt-in `keep_data_disk` variable documented as leak risk.

## What “minimal” should include

Suggested scope (trim only if you justify it in comments):

- `google` provider, `project_id`, `region`, `zone` (GPU-quota zone)
- One `google_compute_instance` with attached GPU, Ubuntu **24.04**, OS Login
- Boot disk sized for Docker build (~100GB+ if building on VM) **or** smaller boot + **one** data disk for models/TensorRT/engines (preferred for teardown clarity: one `google_compute_disk` + attachment, destroyed with instance)
- `metadata_startup_script` (template) that: mounts data disk, installs Docker + NVIDIA driver + **NVIDIA Container Toolkit**, creates dirs under a single mount (e.g. `models/`, `tensorrt/`, `engines/`), enables `compute,utility,video` for NVDEC — aligned with `fastpipe-dev/deploy` and `terraform_101/startup.sh.tpl`
- Firewall: **SSH** from `var.ssh_allowed_cidr` only; **no** public Triton ports (8000–8002)
- Optional: narrow rule or **no** rule for 8765 (document SSH `-L 8765:127.0.0.1:8765`)
- `variables.tf` / `terraform.tfvars.example` / `outputs.tf` (SSH command, instance name, optional tunnel hint)
- `versions.tf` with provider pins

Out of scope for v1 unless trivial: GKE, MIG autoscaling, Cloud Run, multi-region, Artifact Registry (mention as follow-up).

## Teardown checklist (implement in design + README)

After `terraform destroy`, confirm nothing remains that accrues cost:

- [ ] Compute instance terminated
- [ ] GPU released
- [ ] All `google_compute_disk` created by this config deleted (unless `keep_data_disk=true`)
- [ ] Static/external IP released if used
- [ ] Firewall rules removed
- [ ] Custom service accounts / IAM bindings removed
- [ ] No orphaned GCS/AR resources

Provide a short `terraform_draft/terraform/README.md` with: `init` / `plan` / `apply` / `destroy`, required APIs, GPU quota, post-apply steps (upload ONNX, run `host_tensorrt.sh`, `docker build` / `compose up`), and verify `curl localhost:8765/readyz` via SSH.

## Quality bar

- Follow HashiCorp style (project skill: `.cursor/skills/terraform-style-guide/SKILL.md`).
- Verify against Google provider docs for GPU instances and Ubuntu 24.04 on GCE.
- Idempotent startup script with a marker file (pattern from `terraform_101/terraform/startup.sh.tpl`).
- No secrets in git; example tfvars only.

## Deliverables

1. `terraform_draft/terraform/*.tf` (+ `startup.sh.tpl` if used)
2. `terraform_draft/terraform/terraform.tfvars.example`
3. `terraform_draft/terraform/README.md` (operator runbook + destroy guarantee)
4. Optional: one smoke `*.tftest.hcl` for `terraform validate` / plan-only test if cheap

When done, summarize assumptions (GPU type chosen, how models arrive on the VM, whether the image is built on first boot vs prebuilt).

---

## One-line version (if you need it short)

> Write minimal GCP Terraform in `terraform_draft/terraform` to stand up one GPU Ubuntu 24.04 VM that can run `fastpipe-dev/deploy` (Docker + NVIDIA toolkit, data disk for ONNX/TensorRT/engines, SSH-only, tunnel to :8765), reuse ideas from `terraform_101` but target **fastpipe not Triton**, pick a GPU that matches compute **7.5 or 8.6**, and ensure **`terraform destroy` leaves no orphaned disks, IPs, firewalls, or IAM.**