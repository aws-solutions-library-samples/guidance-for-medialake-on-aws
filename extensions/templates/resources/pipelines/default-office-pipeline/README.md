# Default Office Pipeline

Ingests office documents (DOC/DOCX, XLS/XLSX, PPT/PPTX) from any connector, converts them to PDF via headless LibreOffice, and renders a first-page thumbnail — the PDF is registered as the viewing_proxy representation (browser-renderable) and the thumbnail for search cards. Plain PDFs route through the Default Document Pipeline instead.
