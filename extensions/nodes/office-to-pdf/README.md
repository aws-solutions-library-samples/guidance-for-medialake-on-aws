# Office to PDF (LibreOffice)

Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP, RTF, TXT, CSV) to PDF via headless LibreOffice. The PDF is written to the managed Derived bucket with a tenant-scoped key and emitted as a ready-to-register managed component under output.pdf — which document-proxy consumes automatically for thumbnail generation.
