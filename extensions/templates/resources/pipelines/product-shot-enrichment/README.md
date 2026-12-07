# Product Shot Enrichment

Golden-path image enrichment: a manual trigger fans out per image asset, extracts embedded image metadata, generates a product description and tags via the Models Service (prompt compiled by the Prompts Service by prompt_id "product-shot-description", alias "latest"), and writes the result onto the asset's descriptive metadata. The base template is TMDB-free by design; an optional TMDB-enriched variant activates only after the TMDB integration is configured ("configure TMDB to activate").
