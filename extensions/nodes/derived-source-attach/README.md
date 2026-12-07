# Derived Source Attach

After **Derived Source Write**, for each derived asset whose own store Source now covers
its range: `POST /assets` with the derivation and the `source://` location of its own
Source (the assets service writes its one `derived_source` rendition, `source/original` and
`proxy/viewing`, and publishes only `AssetSourceRenditionsChanged`), then
`PUT /assets/{id}/source-renditions` with that rendition as the store describes it. Both
calls are idempotent. It reads the store with the connector's read integration.
