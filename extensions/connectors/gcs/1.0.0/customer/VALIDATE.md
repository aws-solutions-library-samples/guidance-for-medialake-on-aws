# Validate and plan this template

`terraform validate` and `terraform plan` were NOT run when this folder was written (Terraform
was not installed on the build host). Run them once before the first release, against a test
project that has a test bucket you can lose track of.

Needs Terraform 1.5.7 or newer and a Google account with the roles listed in `README.md`.

```
cd extensions/connectors/gcs/1.0.0/customer

terraform fmt -check -diff
terraform init -backend=false
terraform validate
```

Build the one input from a test setup (use your own test values; the short id is 8 lowercase hex):

```
printf '%s' '{"aws_account_id":"123456789012","aws_role_name":"test-role","endpoint_url":"https://example.com/hook","bucket_name":"YOUR_TEST_BUCKET","connector_short_id":"0123abcd","project_id":"YOUR_TEST_PROJECT_ID"}' | base64 -w0 > "$HOME/medialake_setup.txt"
```

Plan, then apply, in the project that owns the bucket:

```
export GOOGLE_PROJECT=YOUR_TEST_PROJECT_ID
terraform init
terraform plan  -var "medialake_setup=$(cat $HOME/medialake_setup.txt)"
terraform apply -var "medialake_setup=$(cat $HOME/medialake_setup.txt)"
terraform destroy -var "medialake_setup=$(cat $HOME/medialake_setup.txt)"
```

Check on a plan:
- Nine Media Lake resources, plus six `google_project_service` and two `terraform_data`.
- No resource of type `google_storage_bucket`, no change to the bucket.
- The one bucket IAM member is `roles/storage.objectViewer`.

Bad-value checks (each must stop with a clear message and make nothing): a `medialake_setup`
that is cut short, a value with an 11-digit account, an `http://` endpoint, an empty role, an
uppercase short id.

Check also on the first run (open points, section 16 of the design):
1. The provider takes its project from `medialake_setup` (`project_id`), so no default project
   is needed. Check that `data.google_project` reads that project's number, that
   `data.google_storage_bucket` has a `project_number` attribute in the pinned provider, and
   that the pool's `name` holds the project number (the read grant's `principalSet` needs it).
2. The Pub/Sub service agent exists when the `serviceAccountTokenCreator` grant is made. If the
   first apply fails with "service account does not exist", rerun it, then tell the maintainers.
3. Sign-in: from an AWS shell in the Media Lake role, `POST https://sts.googleapis.com/v1/token`
   returns a token, and the token lists the bucket.
