resource "google_compute_disk" "data" {
  name = "${var.instance_name}-data"
  type = "pd-balanced"
  zone = var.zone
  size = var.data_disk_size_gb
}

resource "google_compute_instance" "gpu" {
  name         = var.instance_name
  machine_type = var.machine_type
  zone         = var.zone

  tags = local.instance_tags

  # Spot: Google requires preemptible + automatic_restart false, and a termination action.
  # https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/compute_instance
  # https://docs.cloud.google.com/compute/docs/instances/create-use-spot
  scheduling {
    on_host_maintenance         = "TERMINATE"
    automatic_restart           = var.provisioning_model != "SPOT"
    preemptible                 = var.provisioning_model == "SPOT"
    provisioning_model          = var.provisioning_model
    instance_termination_action = var.provisioning_model == "SPOT" ? "STOP" : null
  }

  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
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

  # templatefile on Windows can inject CRLF; Linux treats #!/bin/bash\r as invalid (startup exit 127).
  metadata_startup_script = replace(
    templatefile("${path.module}/startup.sh.tpl", { data_mount = var.data_disk_mount }),
    "\r",
    "",
  )

  metadata = {
    enable-oslogin = "TRUE"
    # Driver install is in startup.sh.tpl (cuda_installer). GCE's install-nvidia-driver runs deprecated install_gpu_driver.py and can race/fail.
  }

  service_account {
    scopes = ["cloud-platform"]
  }

  depends_on = [google_compute_disk.data]
}

# SSH only. Port 8765 is not opened — tunnel after SSH (see outputs).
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