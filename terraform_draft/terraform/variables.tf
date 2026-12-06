variable "project_id" {
  type        = string
  description = "GCP project ID (not the display name)."
}

variable "region" {
  type        = string
  description = "GCP region, e.g. asia-south1."
  default     = "asia-south1"
}

variable "zone" {
  type        = string
  description = "Zone with GPU quota. Default asia-south1-b (Mumbai T4 Spot). T4 also in asia-south1-a. asia-south1-c is L4 only — use with gpu_type nvidia-l4."
  default     = "asia-south1-b"

  validation {
    condition     = var.gpu_type != "nvidia-tesla-t4" || contains(["asia-south1-a", "asia-south1-b"], var.zone)
    error_message = "nvidia-tesla-t4 is only in asia-south1-a and asia-south1-b. asia-south1-c has L4 only (set gpu_type = nvidia-l4 and machine_type = g2-standard-8)."
  }
}

variable "provisioning_model" {
  type        = string
  description = "SPOT (default; standard T4 stock in Mumbai is often unavailable) or STANDARD. A preempted Spot VM stops. Disks keep billing until terraform destroy."
  default     = "SPOT"

  validation {
    condition     = contains(["SPOT", "STANDARD"], var.provisioning_model)
    error_message = "provisioning_model must be SPOT or STANDARD."
  }
}

variable "instance_name" {
  type        = string
  description = "Compute Engine VM name."
  default     = "fastpipe-gpu-1"
}

variable "machine_type" {
  type        = string
  description = "VM shape. n1-standard-8 is a common pairing with one T4."
  default     = "n1-standard-8"
}

variable "gpu_type" {
  type        = string
  description = "Attached GPU. Default T4 — build fastpipe with FP_CUDA_ARCH=75 (see README)."
  default     = "nvidia-tesla-t4"
}

variable "gpu_count" {
  type        = number
  description = "GPUs on the instance (fastpipe uses one)."
  default     = 1
}

variable "boot_disk_size_gb" {
  type        = number
  description = "Boot disk; Docker images and build cache need ~100 GB+ if you build on the VM."
  default     = 120
}

variable "data_disk_size_gb" {
  type        = number
  description = "Persistent disk for ONNX models, host TensorRT layout, engines, and git checkout."
  default     = 200
}

variable "data_disk_mount" {
  type        = string
  description = "Mount point for the attached data disk."
  default     = "/mnt/fastpipe-data"
}

variable "ssh_allowed_cidr" {
  type        = string
  description = "CIDR allowed to SSH to the VM public IP. Use your public IP/32 — not 0.0.0.0/0 in production."
  default     = "0.0.0.0/0"
}

variable "enable_public_ip" {
  type        = bool
  description = "If false, reach the VM via IAP tunnel only (add an IAP firewall rule separately)."
  default     = true
}
