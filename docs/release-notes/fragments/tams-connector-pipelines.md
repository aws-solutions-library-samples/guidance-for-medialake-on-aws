- **connectors:** TAMS connector 1.0.0 no longer processes media itself. It publishes each store
  event as a TAMS event on the platform bus (`TamsFlowSegmentsAdded`, `TamsSourceWatched` and
  the rest of the family, source `media-lake.connectors`), and the pipelines of the **TAMS
  Default Pipelines** package write the source's timeline, its renditions and its derived
  assets. The package is not installed by default: install it from **Templates** before you
  use a TAMS connector, or nothing acts on the
  events. One installation serves every TAMS connector of the tenant. While the package or one
  of its pipelines is missing, the connector page shows a notice with **Install**. Media
  published before the package was installed can be processed again with **Process again
  from** on the source.
