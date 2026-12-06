# Plan-only smoke test (no GCP credentials required for validate; plan needs a project).
variables {
  project_id = "fastpipe-test-project"
}

run "plan_gpu_vm" {
  command = plan

  assert {
    condition     = google_compute_instance.gpu.machine_type == "n1-standard-8"
    error_message = "default machine_type should be n1-standard-8 for T4"
  }

  assert {
    condition     = google_compute_instance.gpu.guest_accelerator[0].type == "nvidia-tesla-t4"
    error_message = "default GPU should be T4"
  }

  assert {
    condition     = google_compute_instance.gpu.scheduling[0].provisioning_model == "SPOT"
    error_message = "default provisioning model should be Spot"
  }

  assert {
    condition     = length(google_compute_firewall.ssh.allow) == 1 && google_compute_firewall.ssh.allow[0].ports[0] == "22"
    error_message = "only SSH should be opened by this module"
  }
}