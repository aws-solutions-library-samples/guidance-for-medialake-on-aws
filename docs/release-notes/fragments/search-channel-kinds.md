- **search:** A search profile channel's `projection` is now the document kind it reads:
  `asset`, `segment` or `entity` (was `asset-search`, `segment-search`, `entity-search`). The
  field names and routes are unchanged. Profiles and binding rows that name the old ids are
  refused rather than translated, so redeploy from scratch as the per-tenant content-index
  change already requires; clients that build profiles must send the new ids.
