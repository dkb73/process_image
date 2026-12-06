terraform {
  required_version = ">= 1.5.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.40"
    }
  }

  # Local state for v1. Point at GCS when you share state across operators.
  # backend "gcs" {
  #   bucket = "your-terraform-state-bucket"
  #   prefix = "fastpipe/gcp"
  # }
}