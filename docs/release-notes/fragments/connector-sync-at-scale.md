- **connectors:** Each running sync reserves Lambda concurrency for its own intake
  function (`connector_sync.intake_reserved_concurrency`, 300 by default) and gives it
  back when the sync ends. Make sure the account can reserve that much while other
  workloads run, or lower the setting in `deploy-config.yaml`; a sync that cannot
  reserve it fails at the start with the amount that was available. The shared
  consumer's pace is set by `connector_sync.consumer_max_concurrency` (100 by
  default). See `infra/deploy-config.example.yaml`.
