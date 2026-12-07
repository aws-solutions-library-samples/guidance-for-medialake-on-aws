- **assets:** Representations registered before representation version ids have no current
  version, so a pipeline re-run on those assets fails at the step that signs a pinned
  representation. After upgrading a deployment that already holds assets, run the backfill once
  from `backend/src/assets`:
  `python -m migration.backfill_representation_versions --table-name <prefix>-<env>-assets`
  (add `--dry-run` first to list what it adopts). It is idempotent and safe while the deployment
  runs. See *Representations registered before version ids* in the operations runbook.
