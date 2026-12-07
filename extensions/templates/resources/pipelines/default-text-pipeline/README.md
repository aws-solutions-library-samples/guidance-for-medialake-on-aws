# Default Text Pipeline

Ingests plain-text assets (txt, markdown, csv, html, xml, json, and caption sidecars) from any connector: copies the source verbatim to the managed Derived bucket as the viewing_proxy (the asset-detail text viewer fetches and renders it), and renders the first lines onto a square WebP thumbnail for search cards. Covers the document sub-types the PDF and Office pipelines do not, plus every timed_text asset and standalone JSON (which classifies as mediaType "other").
