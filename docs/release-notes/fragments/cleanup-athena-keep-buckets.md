- **deploy:** The teardown tool (`cicd/medialake-cleanup.yaml`) now sweeps Athena workgroups.
  Before, it asked boto3 for a paginator that `list_work_groups` does not have, so the call
  failed with `Operation cannot be paginated` and no workgroup or prepared statement was
  removed. It now pages those calls by `NextToken`.
- **deploy:** The teardown tool has a `KeepBuckets` parameter: bucket names the sweep never
  empties or deletes. Before, a source-bundle bucket whose name started with the prefix was
  deleted with the environment. Update the `mlcleanup` stack to get the parameter.
