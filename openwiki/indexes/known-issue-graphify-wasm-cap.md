---
type: Known Issue
title: 'Graphify constraints: 2 GiB extraction cap and non-unique symbol IDs'
description: Graphify whole-repository WASM memory limit, collision defect, and the chunked collision-safe
  extraction workaround.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: tools-knowledge-graphify-extract-sh
  title: tools/knowledge/graphify_extract.sh
  resource: ../../tools/knowledge/graphify_extract.sh
- id: tools-knowledge-merge-area-graphs-js
  title: tools/knowledge/merge_area_graphs.js
  resource: ../../tools/knowledge/merge_area_graphs.js
id: known-issue-graphify-wasm-cap
owners:
- media-platform
provenance:
  extracted:
  - Whole-repo extraction produced 686 WASM aborts; per-area fresh processes produce zero.
  - The WASM module rejects imported memory above 32768 pages (2 GiB); increasing Node old-space to 12
    GiB did not change aborts.
  - 'Raw Graphify node IDs are not unique: backend has 64,432 node records but 62,599 unique short IDs;
    api_handler repeats 27 times and api_models 25 times.'
  - Collision-safe merge on 2026-09-02 produced 121,713 nodes and 315,786 edges; 920 cross-area targets
    resolved, 7,469 targets remained ambiguous and 28,112 missing.
  inferred:
  - Cumulative WASM allocation not released between files is the likely abort mechanism; the exact upstream
    allocator lifecycle was not proven.
---

# Graphify constraints: memory and identity

## 1. Extraction memory ceiling

A whole-repo extraction aborts after enough files even though the same files parse in smaller
runs. The WebAssembly module declares a 32768-page (2 GiB) maximum. More host RAM or Node
`--max-old-space-size` does not raise that linear-memory ceiling.

**Workaround:** `graphify_extract.sh` starts a fresh process for each top-level area. All eight
areas currently extract with zero aborts.

## 2. Raw node IDs are not globally unique

Graphify emits short IDs based on file/symbol names. Examples in the backend raw graph:

- `api_handler` appears 27 times;
- `api_models` appears 25 times;
- `strenum` appears 82 times.

A naïve `Map<id,node>` merge collapsed 1,833 backend node occurrences and fabricated edges between
unrelated domains. Earlier merged-graph statistics and any documentation derived from those edges
were invalid.

## Collision-safe merge

`merge_area_graphs.js` now qualifies each node by `area + source_file + original_id + ordinal`.
It resolves an edge target only when there is one defensible candidate: same file, same code
namespace, unique within area, or unique globally. Ambiguous/missing targets become explicit
unresolved nodes; they are never linked arbitrarily.

Fresh result (the extraction summary, which is no longer committed): 121,713 nodes, 315,786 edges, 920 resolved
cross-area edges and zero extraction aborts. The merge log also reports unresolved/ambiguous counts.

## Usage rule

Use the graph to locate candidate code paths and unambiguous imports. Do not treat `uses`,
rationale-for edges, community labels, unresolved targets, or a short symbol-name match as proof of a
runtime service dependency. Runtime integrations require code/CDK/schema evidence.
