locals {
  network = "default"
}

check "t4_zone" {
  assert {
    condition     = var.gpu_type != "nvidia-tesla-t4" || var.zone != "asia-south1-c"
    error_message = "asia-south1-c has no T4. The running VM is a T4 in asia-south1-b."
  }
}

# Rebuilt from terraform.tfstate of the running VM (serial 22). Do not apply until asked.
# Scheduling: https://registry.terraform.io/providers/hashicorp/google/5.45.2/docs/resources/compute_instance
resource "google_compute_disk" "data" {
  name = "${var.instance_name}-data"
  type = "pd-balanced"
  zone = var.zone
  size = var.data_disk_size_gb

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_compute_instance" "gpu" {
  name         = var.instance_name
  machine_type = var.machine_type
  zone         = var.zone

  tags = ["fastpipe-gpu", "ssh"]

  # Spot, stop on preemption (not delete). Matches the running instance.
  scheduling {
    automatic_restart           = false
    instance_termination_action = "STOP"
    on_host_maintenance         = "TERMINATE"
    preemptible                 = true
    provisioning_model          = var.provisioning_model
  }

  boot_disk {
    initialize_params {
      # Pinned to the image already on the boot disk so a newer Ubuntu image does not replace it.
      image = "https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/images/ubuntu-2404-noble-amd64-v20261205"
      size  = var.boot_disk_size_gb
      type  = "pd-balanced"
    }
  }

  attached_disk {
    source      = google_compute_disk.data.id
    device_name = "fastpipe-data"
    mode        = "READ_WRITE"
  }

  guest_accelerator {
    type  = var.gpu_type
    count = var.gpu_count
  }

  network_interface {
    network = local.network
    dynamic "access_config" {
      for_each = var.enable_public_ip ? [1] : []
      content {}
    }
  }

  metadata = {
    enable-oslogin = "TRUE"
  }

  # Byte-for-byte the script already stored on the instance. NetExtender is not in this script.
  # Installing it here would change instance metadata. Use scripts/install-netextender.sh over SSH instead.
  metadata_startup_script = file("${path.module}/scripts/startup.sh")

  service_account {
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_integrity_monitoring = true
    enable_secure_boot          = false
    enable_vtpm                 = true
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      boot_disk[0].initialize_params[0].image,
    ]
  }

  depends_on = [google_compute_disk.data]
}

resource "google_compute_firewall" "ssh" {
  name    = "${var.instance_name}-allow-ssh"
  network = local.network

  direction = "INGRESS"
  priority  = 1000

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  source_ranges = [var.ssh_allowed_cidr]
  target_tags   = ["ssh"]
}
