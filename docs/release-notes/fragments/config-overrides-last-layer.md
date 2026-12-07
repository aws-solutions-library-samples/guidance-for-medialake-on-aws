- **infra:** The pipeline templates' `ConfigOverrides` parameter now also reaches the settings
  that `deploy-config.yaml` sets, such as `connector_sync`, `cognito`, `neptune`, `reframe` and
  `cloudfront_edge`. Before, an override of those keys was silently ignored. The pipeline writes
  the object to the new `environments.<env>.config_overrides` key in `deploy-config.yaml`, which
  is applied after every other configuration layer; a CDK deployment can set it there directly.
  Unknown keys still fail the synth.
