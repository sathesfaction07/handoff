output "agent_url" {
  value = google_cloud_run_v2_service.agent.uri
}

output "agent_service_account" {
  value = google_service_account.agent.email
}
