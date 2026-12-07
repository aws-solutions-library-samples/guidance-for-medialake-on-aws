- **schema:** `contracts/schema-v2/` is now `contracts/schema/`. Update any
  `contracts/consumers.json` watch glob or tool that reads the old path.
- **schema:** The catalog seeder Lambda is now `{prefix}-{env}-schema-catalog-seeder`. Alarms,
  dashboards or scripts that name `schema-v2-catalog-seeder` must use the new name.
- **schema:** The platform catalog is declared in `backend/src/schema/domain/catalog/`
  (`fields.json`, `blocks.json`, `profiles.json`) instead of Python. Seeded ids, including mount
  ids, are unchanged, so a redeploy finds every record already written.
- **frontend:** The schema feature moved from `features/schema-v2` to `features/schema` and its
  i18n namespace is now `schema`. Saved column layouts on the five schema grids reset once.
