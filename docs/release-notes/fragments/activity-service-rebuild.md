- **audit:** The `/audit` API routes are replaced by `/activity`, `/activity/facets`,
  `/activity/{id}` and `/activity/export`. Update any client that calls `/audit`.
- **permissions:** `platform.audit:*` is renamed `platform.activity:*`, `activity:export` is new,
  and the `view_audit` action is removed. A stored role that carries `view_audit` or
  `platform.audit:*` loses that access: grant `activity:read`, `activity:list`, `activity:export`
  or `platform.activity:*` instead.
- **audit:** Activity is written to one `activity-events-*` index family. The index keeps 7 days
  hot and 30 days in total, and each DynamoDB record expires after 30 days; the Iceberg archive
  is the permanent record. Nothing is migrated: the old `audit-logs-*` and `activity-logs-*`
  indexes are no longer written and age out under their existing lifecycle, and tenant erasure
  still removes their data.
- **audit:** Export files are kept for 7 days. The daily purge worker is removed.
