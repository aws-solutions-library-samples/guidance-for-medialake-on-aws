terraform {
  required_version = ">= 1.5.7"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

# No credentials or region are set here. Infrastructure Manager runs the deployment as the
# service account the person chose. The project is the one named in medialake_setup (the
# bucket's project), so nothing depends on a default project being passed in.
provider "google" {
  project = local.project_id
}
