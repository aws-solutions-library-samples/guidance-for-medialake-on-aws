- **entities:** Development environments (`infra/config/environments/dev/config.json`) now set
  `faces.voice_enrollment_enabled: true`, so a tenant there may set its voiceprint switch to
  `persistent` and use the tenant voice registry. Every tenant still defaults to `off`; nothing
  is processed or stored until an administrator sets it. Staging and production are unchanged.
- **live-source-interviews:** Upgrade the package to 2.4.0 to get the live speaker-turns lane.
  Deploy first, so the schema seeder (version 18) publishes the new `audio.speaker-turns`
  fields before the 1.5.0 pipeline writes them.
