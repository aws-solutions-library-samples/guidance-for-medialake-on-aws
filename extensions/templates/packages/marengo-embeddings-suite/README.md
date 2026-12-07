# Marengo Embeddings Suite

Semantic search over your media library: three pipelines that embed video, image and audio assets with TwelveLabs Marengo Embed 3.0 through the Models Service and store the vectors in the tenant's per-modality vector index. Video and audio produce clip-scoped vectors — one per segment with its own time range — so a natural-language query lands on the shot or passage that matches, not merely on the asset.
