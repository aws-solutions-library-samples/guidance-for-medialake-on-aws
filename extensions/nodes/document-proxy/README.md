# Document Preview & Thumbnail (PDF)

Renders the first page of a source PDF via pdfium (pypdfium2) into a WebP preview (bounded by the max dimension) plus a square WebP thumbnail. Both renditions are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Chains after office-to-pdf automatically (consumes the upstream produced PDF via output.pdf.uri).
