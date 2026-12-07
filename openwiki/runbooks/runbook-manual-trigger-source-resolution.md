---
type: Runbook
title: Triaging manual-trigger source resolution across URI-reading nodes
description: How to classify the 23 nodes that read a source URI off their input when the manual
  trigger supplies a payload without one, and which eight fail silently by fabricating a canonical
  content-bucket path.
status: stable
generated:
  by: agent/kiro
  at: '2026-10-08T09:00:00+00:00'
verified:
- by: process:code-review
  at: '2026-10-08T09:00:00+00:00'
sources:
- id: resolver-reference-external-sfn-step
  title: external-sfn-step handler — the correct Asset Service fallback
  resource: ../../extensions/nodes/external-sfn-step/1.0.0/src/handler.py
- id: resolver-reference-presign-url
  title: presign-url handler — the representation resolver itself
  resource: ../../extensions/nodes/presign-url/1.0.0/src/handler.py
- id: resolver-reference-analyze-image
  title: analyze-image handler — purpose-ladder resolution
  resource: ../../extensions/nodes/analyze-image/1.0.0/src/handler.py
---

# Manual-Trigger Source-Resolution Triage — 23 URI-reading nodes

## Context

The manual trigger can inject more than one payload shape. When the first node is
one of the 23 that read a source URI off their input, the run fails if the shape
it received lacks a usable URI. The worst variant is silent: 8 nodes fall back to
a **fabricated canonical `CONTENT_BUCKET` path**
(`s3://<content-bucket>/tenants/<tenant>/assets/<asset_id>`), which does not point
at the real master for by-reference or managed-proxy assets, so the failure
surfaces downstream as a HeadObject / `1404` in MediaConvert (or an equivalent
open error) instead of a clear "no source" error at the node.

Not all 23 need porting. Some legitimately consume **upstream intermediate bytes**
and correctly stay as `{{nodes.*}}` references. This triage classifies each.

## Method

Read each node's source-resolution path in `extensions/nodes/*/src`. Classified by
what the node reads and how it degrades when the trigger supplies only `asset_id`.

## Categories

- **B — Fabricates a canonical `CONTENT_BUCKET` path (priority fix).** Silent
  wrong-path failure mode. The fallback should resolve via `ctx.assets.resolve(...)`
  (a real representation, any bucket) instead of string-building the canonical path.
- **A — Reads a source asset URI, does not yet resolve it.** Needs either an
  upstream resolver (the `presign-url → upstream` pattern) or a built-in
  `resolve()` fallback. Fails cleanly today, or fabricates only in one branch.
- **SAFE — Already resolves the source correctly.** Uses `ctx.assets.resolve(...)`
  or the Asset Service route from `asset_id`. Reference implementations; no action.
- **C — Consumes upstream intermediate bytes.** Reads an artifact produced by an
  upstream node (proxy location, frames prefix, produced JSON, transcript, crops).
  Correctly a `{{nodes.*}}` reference; no action.

## Triage table

| # | Node | Category | What it reads / why |
|---|------|----------|---------------------|
| 1 | analyze-image | SAFE | `ctx.assets.resolve(viewing_proxy→source_original→original)`, or explicit `imageUri` bypass for a single frame |
| 2 | audio-proxy | **B** | config → upstream → **canonical fabrication** |
| 3 | blend-to-glb | **B** | config → upstream → **canonical fabrication** |
| 4 | document-proxy | **B** | upstream produced PDF (`data.pdf.uri`) → ingest → **canonical fabrication** (mixed: primary is upstream) |
| 5 | external-sfn-step | SAFE | reads source pointer; **falls back to `_resolve_asset_source_uri(ctx, asset_id)` via Asset Service** — the correct pattern |
| 6 | extract-frames | **A** | source video via `config.sourceUri` / upstream `source_uri`/`s3_uri`/`uri`; no canonical fabrication |
| 7 | extract-lower-third-frames | **B** | config → upstream → **canonical fabrication** |
| 8 | face-plan | C | frames artifact + asset_id (upstream frames) |
| 9 | frame-extract-plan | C | `output_location` from mediaconvert-proxy-finalize (upstream proxy) |
| 10 | generate-embeddings | SAFE | `ctx.assets.resolve(asset_id, purpose=...)` |
| 11 | generate-webvtt | C | transcript / segments produced upstream |
| 12 | image-metadata | **B** | config → upstream → **canonical fabrication** |
| 13 | image-proxy | **B** | config → upstream → **canonical fabrication** |
| 14 | load-output | C | produced JSON output (`{{nodes.*}}`) or `get_metadata` |
| 15 | mediaconvert-proxy-finalize | C | MediaConvert job output location (upstream) |
| 16 | mediaconvert-submit | **A** | `upstream` reads `uri`; `asset_service` branch fabricates via `asset_uri()` — patched with `presign-url → upstream` |
| 17 | model-proxy | **B** | config → upstream → **canonical fabrication** |
| 18 | office-to-pdf | **B** | config → upstream → **canonical fabrication** |
| 19 | presign-url | SAFE | resolves the representation via the Asset Service resolver route (it *is* the resolver) |
| 20 | read-lower-thirds | C | crops / frames produced upstream |
| 21 | s3-copy | C | `sourceUri` as literal or `{{nodes.*.output}}` reference |
| 22 | shot-plan | C | `frames_prefix` produced upstream |
| 23 | transcribe-submit | **A** | audio `s3://` from config/upstream; designed to pair with a `presign-url` upstream |

## Summary

- **B (fabricate canonical) — 8, priority:** audio-proxy, blend-to-glb,
  document-proxy, extract-lower-third-frames, image-metadata, image-proxy,
  model-proxy, office-to-pdf.
- **A (reads source, needs resolution/porting) — 3:** extract-frames,
  mediaconvert-submit, transcribe-submit.
- **SAFE (already resolves) — 4:** analyze-image, external-sfn-step,
  generate-embeddings, presign-url.
- **C (upstream intermediate, no action) — 8:** face-plan, frame-extract-plan,
  generate-webvtt, load-output, mediaconvert-proxy-finalize, read-lower-thirds,
  s3-copy, shot-plan.

## Recommendations

1. **Structural fix (closes B for all triggers):** replace the fabricated canonical
   fallback in the 8 with `ctx.assets.resolve(...)` returning a real representation
   URI (mirroring `external-sfn-step` / `analyze-image`). Choose the purpose ladder
   per node (e.g. `viewing_proxy → source_original → original`).
2. **A nodes:** either adopt the same `resolve()` fallback, or the graph-level
   `presign-url → upstream` pattern (no per-node code change) — the workaround
   already proven on face-appearances.
3. **SAFE / C:** no action; SAFE nodes are the copy-from reference for #1.
4. Also flag (outside the 8, same fabrication): `source-media-info`
   (video-media-info) and `mediaconvert-submit`'s `asset_service` branch build the
   identical canonical path.

## Confidence notes

- The 8 B-category nodes and the SAFE resolvers (analyze-image, external-sfn-step,
  generate-embeddings, presign-url) were confirmed by reading their resolution code.
- `face-plan` and `generate-webvtt` were classified as C by role and wiring rather
  than a line-by-line read of their handlers; confirm before relying on them for a
  code change.

## Where this sits

The node inventory this triage walks, and the handler contracts each category refers to,
are described in [the nodes domain concept](../domains/nodes/overview.md). The resolver
implementations named as references above are `external-sfn-step`, `presign-url` and
`analyze-image`, recorded in `sources` at the top of this document.
