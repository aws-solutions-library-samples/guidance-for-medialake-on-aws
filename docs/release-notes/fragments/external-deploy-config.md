- **infra:** A deploy can now apply a deploy config kept in S3. Set the pipeline's
  `ExternalConfigS3Uri` parameter, or run `make deploy EXTERNAL_CONFIG=s3://<bucket>/<key>`.
  The file has the shape of `deploy-config.yaml`, and its values win over every other
  setting, including the resource prefix, the Region, the account, `ConfigOverrides` and
  the initial user. Each of the initial user's email, first name and last name falls back
  to the pipeline parameters when the file does not set it. The deploy stops if the file
  cannot be read or is not valid, and it stops before moving a deployed environment to a
  new prefix unless you allow that. The applied object and version are recorded in SSM.
  `make resolve-config EXTERNAL=... DRY_RUN=1` previews which settings would change.
- **infra:** The pipeline's initial user parameters may be left empty when an external
  deploy config is set. Changing the initial user's email on an existing deployment adds a
  new administrator; the earlier one stays until you remove it.
