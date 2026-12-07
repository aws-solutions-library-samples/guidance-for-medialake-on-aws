- **models:** The `demucs-serving` and `allin1-serving` 1.0.0 images now start on the mount that a
  Self-hosted installation stages. They used to require a file that only the removed audio models
  stack wrote, so `demucs-htdemucs` and `allin1-structure` installations ended `PROVISION_FAILED`.
  Deploy `<prefix>-<env>-PipelineNodeBuildStack` first, then reinstall both models from
  **Workflows > AI Models > Self-hosted**.
