output "data_disk_mount" {
  description = "Data disk mount path on the VM."
  value       = var.data_disk_mount
}

output "data_disk_name" {
  description = "Name of the attached data disk."
  value       = google_compute_disk.data.name
}

output "ssh_command" {
  description = "SSH to the running GPU VM."
  value       = "gcloud compute ssh ${google_compute_instance.gpu.name} --zone=${var.zone} --project=${var.project_id}"
}

output "fastpipe_tunnel_command" {
  description = "SSH tunnel for the bridge. The page is http://localhost:8765. Do not publish port 8765."
  value       = "gcloud compute ssh ${google_compute_instance.gpu.name} --zone=${var.zone} --project=${var.project_id} --ssh-flag=\"-N\" --ssh-flag=\"-L 8765:127.0.0.1:8765\""
}

output "vm_name" {
  description = "Instance name."
  value       = google_compute_instance.gpu.name
}

output "vm_public_ip" {
  description = "Public IP. Changes if the Spot VM is stopped and started again."
  value       = try(google_compute_instance.gpu.network_interface[0].access_config[0].nat_ip, "")
}

output "vm_zone" {
  description = "Zone of the instance."
  value       = var.zone
}
