# Text Proxy & Thumbnail

Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions) as a viewable asset: copies the source bytes verbatim to the managed Derived bucket as the viewing proxy (only managed bytes ride the /media/proxy/* behavior), and renders the first lines onto a square WebP thumbnail for search cards. Binary bytes are refused rather than proxied. Both outputs are emitted as ready-to-register managed components for representation-register.
