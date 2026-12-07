# TAMS Default Pipelines

What a TAMS connector's events do. The connector receives the store's webhooks (or polls the store), translates each delivery and publishes one event per watched source on the event bus; nothing processes them in the background. These two pipelines trigger on those events, in order per watched source, and name no connector, so one install serves every TAMS connector the tenant has.

- `default-tams-pipeline` (Default TAMS Pipeline), the media path: keeps each source asset's timeline at the live edge, mints and times its derived assets, writes their own store Sources when the connector's write-back is on, attaches them as the derived assets' renditions, and deletes them when a derived asset is purged.
- `tams-webhook-pipeline` (TAMS Webhook Pipeline), the catalogue path: keeps each source asset's renditions in step with the store, and moves where its media starts when the store deletes segments.

Not installed by default: TAMS is not a common connector, so neither the package nor its pipelines is hydrated. An administrator installs it from the templates catalog. Without it the connector still watches sources and publishes events, and nothing consumes them; the connector page shows an Install notice. Needs connector 2.4.0 or later and the `pipelines` capability.

The poster and window analysis pipelines (`live-source-essentials`, `live-source-analysis`) are separate and generic: they start on the assets service's `MediaWindowReady`, which the timeline this package writes produces.
