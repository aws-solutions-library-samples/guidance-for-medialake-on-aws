"""Search Service — read-only full-text + faceted asset search over OpenSearch.

Reads the shared ``assets-0001`` index (projected by the asset indexer). The
type/sub-type vocabulary mirrors the asset model: ``asset_type`` is the closed
media-type axis (video/audio/image/…) and ``format`` is the open sub-type axis
(mp4/jpg/dpx). ``purposes`` is the union of representation purposes on an asset.
"""
