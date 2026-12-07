- **search:** The asset search projection moves to revision 5 (one member per active
  representation, built from its technical shape, and the rendition and dialogue-audio facets).
  A new revision starts empty on an environment that already holds assets: after deploying,
  replay one `AssetMetadataUpdated` event per asset as described in
  `openwiki/runbooks/runbook-search-projection-reindex.md`. A new environment needs nothing.
  The seeded default search profile gains the seven facets; a profile you edited is not
  reseeded, so add them to it yourself.
