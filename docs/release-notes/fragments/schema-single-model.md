- **schema:** Redeploy from scratch. Schema records, relationship types and mounts changed shape
  and nothing migrates them: relationship types are kebab-case (`part-of`, `same-as`,
  `based-in`), entity types are catalog blocks, and a mount no longer takes `position`.
- **schema:** Clients that create mounts must stop sending `position`, which is now a 400. Mount
  a representation-scope block (`embedded.exif`, `embedded.iptc`, `embedded.xmp`,
  `embedded.id3`) and narrow it to renditions with `purposes`, for example `["proxy"]`.
- **schema:** Consumers of the `Schema*` and `NamespaceConfigUpdated` events must subscribe to
  the `Block*` events instead, and read `GET /schemas/blocks`. `POST /schemas/update-availability`
  and `POST /indexes/search-indexes/{id}/apply-mapping` are removed.
