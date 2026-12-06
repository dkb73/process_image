# terraform_draft

GCP Terraform for one GPU VM that runs the fastpipe container in this repository. The HCL is in
[`terraform/`](terraform/). The operator steps, including the failures from the December 2026 bring-up,
are [RUNBOOK.md](RUNBOOK.md).

`terraform.tfvars`, Terraform state, and `.terraform/` stay out of git.

Reference material in this repository:

- Container contract: [`fastpipe-dev/deploy/`](../fastpipe-dev/deploy/), [`docs/docker.md`](../docs/docker.md)
- Pipeline and service: [`fastpipe/`](../fastpipe/), [`docs/service.md`](../docs/service.md)
- Detector ONNX: [`fastpipe-dev/models/`](../fastpipe-dev/models/)

[`PROMPT.md`](PROMPT.md) is the original authoring brief. [RUNBOOK.md](RUNBOOK.md) is what to follow now. A local
`terraform_101/` sketch (Triton-oriented, not in this repository) was the pattern source for the disk and the
bootstrap.
