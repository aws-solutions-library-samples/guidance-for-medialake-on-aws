# Analyze Image

Sends an image to a multimodal (vision) model with a prompt compiled by the Prompt Service to extract topics, summarize, describe, classify, or caption. The image is either an asset's own representation or an explicit S3 URI (e.g. an extracted video frame), so the node also serves frame-level analysis. Map-eligible: read-only, one image per invocation.

## 1.3.0 — an unset Reasoning Effort is Low (fix)

1.2.0's manifest and description give Reasoning Effort a default of Low, but the
handler read an absent value as None and sent no reasoning setting, so a pipeline
that never set the field ran Claude Sonnet 5.5 at its high default effort. 1.3.0
sends `low` when the field is absent; None or an empty value still sends no
reasoning setting. Inputs and outputs are unchanged.
