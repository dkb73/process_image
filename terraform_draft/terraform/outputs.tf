output "data_disk_mount" {
  description = "Mount path for models, TensorRT, and engines on the VM."
  value       = var.data_disk_mount
}

output "data_disk_name" {
  description = "Persistent disk resource name (deleted on terraform destroy)."
  value       = google_compute_disk.data.name
}

output "fastpipe_tunnel_command" {
  description = "Forward the service to your laptop (bridge has no auth; loopback publish on the VM)."
  # Windows gcloud uses plink; `-- -L` is not forwarded. --ssh-flag works on Windows and Linux.
  value       = "gcloud compute ssh ${google_compute_instance.gpu.name} --zone=${google_compute_instance.gpu.zone} --project=${var.project_id} --ssh-flag=\"-N\" --ssh-flag=\"-L 8765:127.0.0.1:8765\""
}

output "runbook_on_vm" {
  description = "Path on the VM for the end-to-end fastpipe operator script (after you copy or clone the repo)."
  value       = "${var.data_disk_mount}/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh"
}

output "ssh_command" {
  description = "SSH via gcloud (OS Login)."
  value = var.enable_public_ip ? (
    "gcloud compute ssh ${google_compute_instance.gpu.name} --zone=${google_compute_instance.gpu.zone} --project=${var.project_id}"
    ) : (
    "gcloud compute ssh ${google_compute_instance.gpu.name} --zone=${google_compute_instance.gpu.zone} --project=${var.project_id} --tunnel-through-iap"
  )
}

output "vm_name" {
  value = google_compute_instance.gpu.name
}

output "vm_public_ip" {
  description = "Public NAT IP when enable_public_ip is true."
  value       = var.enable_public_ip ? google_compute_instance.gpu.network_interface[0].access_config[0].nat_ip : null
}

output "vm_zone" {
  value = google_compute_instance.gpu.zone
}

output "next_steps" {
  description = "Post-apply checklist for the fastpipe container."
  value       = <<-EOT
    1. SSH: terraform output -raw ssh_command
    2. Bootstrap log: sudo tail -f /var/log/fastpipe-bootstrap.log
    3. GPU: nvidia-smi
    4. Data disk: df -h ${var.data_disk_mount}
    5. Clone or copy this repo to ${var.data_disk_mount}/workspace/process_image (terraform_draft is inside it).
    6. On the VM: sudo bash ${var.data_disk_mount}/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh
       (copies det_r384.onnx from the repo; downloads rec_edgeface_s.onnx)
    7. The script waits until http://127.0.0.1:8765/readyz returns 200.
    8. From the laptop: terraform output -raw fastpipe_tunnel_command then open http://localhost:8765 in Chrome.
  EOT
}