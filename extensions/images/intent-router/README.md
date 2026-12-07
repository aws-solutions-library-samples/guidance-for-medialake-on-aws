# Intent Router

llama.cpp serving one small GGUF, answering which search channels matter for a query as a grammar-constrained emphasis object. Declares NO base_image on purpose: it has a single consumer, so a shared base would be a layer with nothing to share, and it copies none of the node middleware because it is invoked by the search API rather than by a pipeline. Contains no model — the GGUF's S3 location and pinned digest arrive as env vars and the artifact is downloaded to /tmp on cold start and re-verified there.
