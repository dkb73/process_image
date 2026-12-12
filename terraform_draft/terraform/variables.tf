variable "project_id" {
  description = "GCP project ID (not the display name)."
  type        = string
}

variable "region" {
  description = "GCP region. The running VM is in asia-south1."
  type        = string
  default     = "asia-south1"
}

variable "zone" {
  description = "Zone of the running Spot T4. Changing this forces a new VM. Do not change it while fastpipe-gpu-1 is in use."
  type        = string
  default     = "asia-south1-b"
}

variable "instance_name" {
  description = "Name of the running Compute Engine VM. Do not rename it."
  type        = string
  default     = "fastpipe-gpu-1"
}

variable "machine_type" {
  description = "CPU/RAM shape. The GPU is attached separately. Matches the running VM."
  type        = string
  default     = "n1-standard-8"
}

variable "gpu_type" {
  description = "Accelerator type on the running VM."
  type        = string
  default     = "nvidia-tesla-t4"
}

variable "gpu_count" {
  description = "Number of GPUs attached to the VM."
  type        = number
  default     = 1
}

variable "provisioning_model" {
  description = "Must stay SPOT. This state is the Spot VM that is already running. STANDARD would be a different machine."
  type        = string
  default     = "SPOT"

  validation {
    condition     = var.provisioning_model == "SPOT"
    error_message = "provisioning_model must stay SPOT so this configuration still describes fastpipe-gpu-1."
  }
}

variable "boot_disk_size_gb" {
  description = "Boot disk size in GB. Matches the running VM."
  type        = number
  default     = 100
}

variable "data_disk_size_gb" {
  description = "Data disk size in GB. Matches the running disk fastpipe-gpu-1-data."
  type        = number
  default     = 120
}

variable "ssh_allowed_cidr" {
  description = "Only this range may open SSH. RTSP is outbound. Do not open port 554 or 8080."
  type        = string
}

variable "enable_public_ip" {
  description = "The running VM has a public IP so gcloud SSH works. The bridge stays on loopback."
  type        = bool
  default     = true
}

variable "data_disk_mount" {
  description = "Mount path created by the startup script already on the VM."
  type        = string
  default     = "/mnt/fastpipe-data"
}
