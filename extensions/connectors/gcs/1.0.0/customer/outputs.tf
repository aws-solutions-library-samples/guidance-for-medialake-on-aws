# Nothing is needed back by Media Lake: it derives every name from the connector's short id.
# These outputs only help a person check the result in the console.

output "workload_identity_pool" {
  description = "Full name of the workload identity pool."
  value       = google_iam_workload_identity_pool.medialake.name
}

output "push_service_account" {
  description = "Service account Pub/Sub signs each push with."
  value       = google_service_account.push.email
}

output "topic" {
  description = "Pub/Sub topic that receives the bucket's notices."
  value       = google_pubsub_topic.events.id
}

output "subscription" {
  description = "Push subscription that sends notices to Media Lake."
  value       = google_pubsub_subscription.push.id
}
