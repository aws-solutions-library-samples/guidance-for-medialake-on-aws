# Customer side of the Media Lake Google Cloud Storage connector.
#
# Gives Media Lake read and list rights on ONE bucket, and sends that bucket's change
# notices to Media Lake. It never writes to, or manages, the bucket or its objects.

locals {
  setup = try(jsondecode(base64decode(var.medialake_setup)), {})

  # try(...) keeps these defined for a bad value, so the checks below can show their own message.
  aws_account_id = try(tostring(local.setup["aws_account_id"]), "")
  aws_role_name  = try(tostring(local.setup["aws_role_name"]), "")
  endpoint_url   = try(tostring(local.setup["endpoint_url"]), "")
  bucket_name    = try(tostring(local.setup["bucket_name"]), "")
  short_id       = try(tostring(local.setup["connector_short_id"]), "")
  project_id     = try(tostring(local.setup["project_id"]), "")

  name_id      = "medialake-${local.short_id}"
  push_account = "medialake-push-${local.short_id}"
  labels       = { "managed-by" = "medialake" }

  pool_name = google_iam_workload_identity_pool.medialake.name
}

# Stops the run, before anything is made, when a value inside medialake_setup is wrong.
resource "terraform_data" "setup_check" {
  input = var.medialake_setup

  lifecycle {
    precondition {
      condition     = can(regex("^[0-9]{12}$", local.aws_account_id))
      error_message = "medialake_setup: aws_account_id must be exactly 12 digits. The value may be truncated; copy it again from the Media Lake setup screen."
    }
    precondition {
      condition     = can(regex("^[A-Za-z0-9+=,.@_-]{1,64}$", local.aws_role_name))
      error_message = "medialake_setup: aws_role_name must be a non-empty AWS role name (letters, digits and + = , . @ _ -). The value may be truncated; copy it again."
    }
    precondition {
      condition     = can(regex("^https://[^\\s\"'\\\\]+$", local.endpoint_url))
      error_message = "medialake_setup: endpoint_url must be an https address. The value may be truncated; copy it again from the Media Lake setup screen."
    }
    precondition {
      condition     = can(regex("^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$", local.bucket_name))
      error_message = "medialake_setup: bucket_name must be a non-empty Cloud Storage bucket name. The value may be truncated; copy it again."
    }
    precondition {
      condition     = can(regex("^[0-9a-f]{8}$", local.short_id))
      error_message = "medialake_setup: connector_short_id must be 8 lowercase hex characters. The value may be truncated; copy it again from the Media Lake setup screen."
    }
    precondition {
      condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", local.project_id))
      error_message = "medialake_setup: project_id must be a Google Cloud project ID (6 to 30 lowercase letters, digits and hyphens). The value may be truncated; copy it again from the Media Lake setup screen."
    }
  }
}

# The bucket's project, named in medialake_setup. Read only for its number.
data "google_project" "this" {
  project_id = local.project_id
  depends_on = [terraform_data.setup_check]
}

# The customer's bucket, read only. It is a data source on purpose: this template never
# creates, changes or deletes the bucket.
data "google_storage_bucket" "source" {
  name       = local.bucket_name
  depends_on = [terraform_data.setup_check]
}

# Cloud Storage sends notices from the bucket's own project, so the project named in
# medialake_setup must be the bucket's.
resource "terraform_data" "bucket_check" {
  input = data.google_storage_bucket.source.name

  lifecycle {
    precondition {
      condition     = tostring(data.google_storage_bucket.source.project_number) == tostring(data.google_project.this.number)
      error_message = "The bucket named in medialake_setup is not in the project named there. In Media Lake, the connector's project ID must be the bucket's own project."
    }
  }
}

data "google_storage_project_service_account" "gcs" {
  project    = local.project_id
  depends_on = [google_project_service.api]
}

resource "google_project_service" "api" {
  for_each = toset([
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
    "pubsub.googleapis.com",
    "storage.googleapis.com",
    "cloudresourcemanager.googleapis.com",
  ])

  project            = local.project_id
  service            = each.value
  disable_on_destroy = false

  depends_on = [terraform_data.setup_check]
}

# ---- Sign-in: Media Lake's AWS role -> Google, no key -----------------------------------

resource "google_iam_workload_identity_pool" "medialake" {
  project                   = local.project_id
  workload_identity_pool_id = local.name_id
  display_name              = "Media Lake ${local.short_id}"
  description               = "Lets one Media Lake AWS role read one bucket. Managed by Media Lake."

  depends_on = [google_project_service.api]
}

resource "google_iam_workload_identity_pool_provider" "aws" {
  project                            = local.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.medialake.workload_identity_pool_id
  # Google requires a provider id of 4 to 32 characters ("aws" was refused by a real run).
  # The worker signs in with the same id (gcs_auth.POOL_PROVIDER_ID).
  workload_identity_pool_provider_id = "medialake-aws"
  display_name                       = "Media Lake AWS role"

  attribute_mapping = {
    "google.subject"     = "assertion.arn"
    "attribute.aws_role" = "assertion.arn.extract('assumed-role/{role}/')"
    "attribute.account"  = "assertion.account"
  }

  # Both must match: this account AND this role. No other role or account can use the pool.
  attribute_condition = "attribute.account == \"${local.aws_account_id}\" && attribute.aws_role == \"${local.aws_role_name}\""

  aws {
    account_id = local.aws_account_id
  }
}

# Read and list on the one bucket, for that one role. Nothing at project level, no write.
resource "google_storage_bucket_iam_member" "read" {
  bucket = data.google_storage_bucket.source.name
  role   = "roles/storage.objectViewer"
  member = "principalSet://iam.googleapis.com/${local.pool_name}/attribute.aws_role/${local.aws_role_name}"

  depends_on = [google_iam_workload_identity_pool_provider.aws, terraform_data.bucket_check]
}

# ---- Events: bucket -> topic -> push subscription -> Media Lake ---------------------------

resource "google_pubsub_topic" "events" {
  project = local.project_id
  name    = local.name_id
  labels  = local.labels

  depends_on = [google_project_service.api]
}

# Lets the project's Cloud Storage service agent publish to this topic only.
resource "google_pubsub_topic_iam_member" "storage_publish" {
  project = local.project_id
  topic   = google_pubsub_topic.events.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"
}

resource "google_storage_notification" "events" {
  bucket         = data.google_storage_bucket.source.name
  topic          = google_pubsub_topic.events.id
  payload_format = "NONE"
  event_types    = ["OBJECT_FINALIZE", "OBJECT_DELETE", "OBJECT_ARCHIVE"]

  depends_on = [google_pubsub_topic_iam_member.storage_publish, terraform_data.bucket_check]
}

# The identity Pub/Sub signs each push with. It holds no rights on any resource.
resource "google_service_account" "push" {
  project      = local.project_id
  account_id   = local.push_account
  display_name = "Media Lake push ${local.short_id}"
  description  = "Signs the notices Pub/Sub sends to Media Lake. Managed by Media Lake."

  depends_on = [google_project_service.api]
}

# Lets the project's Pub/Sub service agent create tokens for THIS service account only.
resource "google_service_account_iam_member" "pubsub_mint" {
  service_account_id = google_service_account.push.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"

  # Pub/Sub makes its service agent when the project first uses it. Waiting for the topic
  # makes it more likely the agent exists when this grant names it.
  depends_on = [google_pubsub_topic.events]
}

resource "google_pubsub_subscription" "push" {
  project = local.project_id
  name    = local.name_id
  topic   = google_pubsub_topic.events.id
  labels  = local.labels

  ack_deadline_seconds       = 30
  message_retention_duration = "604800s"

  # An empty ttl means the subscription never expires.
  expiration_policy {
    ttl = ""
  }

  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "600s"
  }

  push_config {
    push_endpoint = local.endpoint_url

    oidc_token {
      service_account_email = google_service_account.push.email
      audience              = local.endpoint_url
    }
  }

  depends_on = [google_service_account_iam_member.pubsub_mint]
}
