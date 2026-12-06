# GCP Terraform: fastpipe end-to-end

Minimal Terraform for the **fastpipe container** ([`fastpipe-dev/deploy/`](../../fastpipe-dev/deploy/),
documented in [`docs/docker.md`](../../docs/docker.md)): GPU-resident `fastpipe`, `bridge.py` on port **8765**,
Docker health check on `/readyz`. This is not the old Triton path (removed from `main` at `6738c76`).

Operator steps, including the failures from the December 2026 bring-up, are in [`RUNBOOK.md`](../RUNBOOK.md).
Patterns were adapted from a local `terraform_101/terraform` sketch that is not in this repository.

## GPU choice

| Your GPU | GCP `gpu_type` | Typical `machine_type` | Binary SASS |
|----------|----------------|-------------------------|-------------|
| **NVIDIA T4** (default here) | `nvidia-tesla-t4` | `n1-standard-8` | **75** (also in `CMakeLists.txt` with 86) |
| NVIDIA L4 | `nvidia-l4` | `g2-standard-8` | **86** |

`fastpipe/CMakeLists.txt` builds **75 and 86**. The VM image build does not override that.

## What Terraform creates

- One Ubuntu **24.04** **Spot** VM with **one GPU**, OS Login, boot disk + **one data disk**. If Google preempts it, the VM **stops**. Disks keep billing until `terraform destroy`.
- **SSH** firewall only (`var.ssh_allowed_cidr`) — **no** public rule for port 8765
- Startup script: data disk, Docker, NVIDIA driver, NVIDIA Container Toolkit

`terraform destroy` removes the VM, GPU, firewall, and **data disk**.

## Commands

From this repository:

```bash
cd terraform_draft/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform plan
terraform apply
```

After apply:

```bash
terraform output -raw ssh_command
terraform output -raw next_steps
```

`next_steps` tells you to put this repo at `/mnt/fastpipe-data/workspace/process_image` and run
`terraform_draft/terraform/scripts/run-fastpipe-e2e.sh` from that checkout. Full sequence:
[`RUNBOOK.md`](../RUNBOOK.md).

## Teardown

`terraform destroy` from this directory. Confirm no instance `fastpipe-gpu-1`, no disk `fastpipe-gpu-1-data`, no firewall `fastpipe-gpu-1-allow-ssh` (names follow `instance_name`).

## Out of scope

PostgreSQL / the recorder (`fastpipe/recorder/`, `fastpipe-dev/recorder/`). Not required for a `/readyz` + video-file smoke test.

## Assumptions

- Spot T4 in Mumbai (**default zone `asia-south1-b`**; fallback `asia-south1-a`; `asia-south1-c` is L4 only and blocked for T4 in `variables.tf`)
- Image built on the VM, not during `apply`
- Port 8765 only via SSH tunnel
