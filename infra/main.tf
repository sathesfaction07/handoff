# The production agent on Cloud Run, calling Gemini through Vertex AI with its own service
# account, and the customer's existing API with a token held in Secret Manager.
#
# This is validated in CI (`terraform validate`) and never applied by this repository: the
# portfolio runs at zero cost. Applying it needs a project with billing enabled.

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  services = [
    "run.googleapis.com",
    "aiplatform.googleapis.com",
    "secretmanager.googleapis.com",
    "artifactregistry.googleapis.com",
  ]
}

resource "google_project_service" "apis" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  repository_id = "handoff"
  format        = "DOCKER"
  location      = var.region
  depends_on    = [google_project_service.apis]
}

# The agent runs as its own identity: it may call Vertex AI and read one secret, nothing else.
resource "google_service_account" "agent" {
  account_id   = "handoff-agent"
  display_name = "Handoff support agent"
}

resource "google_project_iam_member" "agent_vertex" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.agent.email}"
}

resource "google_secret_manager_secret" "customer_api_token" {
  secret_id = "handoff-customer-api-token"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "agent_reads_token" {
  secret_id = google_secret_manager_secret.customer_api_token.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent.email}"
}

resource "google_cloud_run_v2_service" "agent" {
  name     = "handoff-agent"
  location = var.region
  # Reachable only from inside the VPC and through the load balancer in front of the chat UI.
  ingress = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"

  template {
    service_account = google_service_account.agent.email
    # Conversations live in instance memory (see src/handoff/server.py), so keep each on
    # one instance until HANDOFF_SESSIONS names a shared store.
    session_affinity = true
    scaling {
      min_instance_count = 0
      max_instance_count = var.max_instances
    }
    containers {
      image = "${var.region}-docker.pkg.dev/${var.project_id}/handoff/agent:${var.image_tag}"
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "true"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "HANDOFF_MODEL"
        value = var.model
      }
      env {
        name  = "CUSTOMER_API_URL"
        value = var.customer_api_url
      }
      env {
        name  = "HANDOFF_TODAY" # the calendar; the tests use a fixed day in 2020
        value = "real"
      }
      env {
        name = "CUSTOMER_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.customer_api_token.secret_id
            version = "latest"
          }
        }
      }
      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }
      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }
  depends_on = [google_project_service.apis, google_secret_manager_secret_iam_member.agent_reads_token]
}
