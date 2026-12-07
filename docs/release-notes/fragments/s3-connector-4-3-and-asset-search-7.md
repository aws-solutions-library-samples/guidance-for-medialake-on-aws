- **connectors:** S3 connector 4.3.0 combines the 4.x line with the object-version reads of
  3.7.0, and it is the S3 version to upgrade to (where the `asset-versions` and
  `service-caller-proof` actions say 3.7.0, read 4.3.0). Deploy the whole application: the
  `<prefix>-<env>-ConnectorSettingsMigrationStack` and
  `<prefix>-<env>-ServiceIdentityMigrationStack` deploys move every S3 connector below 4.3.0
  onto it. Before you require caller proofs from `connector-worker`, check that the connector
  list shows no S3 connector below 4.3.0, and upgrade any that remain.
- **agents:** The interface agent moves to 2.0.3, which adds the signed service identity to
  every run-contract call. The image builds when `<prefix>-<env>-AgentsServiceStack` deploys;
  deploy that stack before you tighten `api.caller_proof_required`.
- **templates:** A tenant on `news-persona-package` 5.10.x upgrades straight to 6.1.0. Releases
  6.0.0 to 6.0.2 do not install the story entity type, the part-of-story relationship, the live
  interview summary prompt or the person-faces pipeline, and 6.1.0 installs them again.
- **search:** The asset search projection moves to revision 7 (`asset-search-000007`), which
  carries the `storage_tier` facet together with the Live facet, the per-representation
  technical members and the rendition and dialogue facets. Where the `asset-storage-tiering`
  action says revision 6, read 7. A new revision starts empty on an environment that already holds assets, and asset search
  returns partial results until it is refilled. After deploying, replay one
  `AssetMetadataUpdated` event per asset as described in
  `openwiki/runbooks/runbook-search-projection-reindex.md`. A new environment needs nothing.
