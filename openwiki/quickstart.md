---
type: Quickstart
title: Media Lake 2.0 — where knowledge lives
description: Entry page and task-routing map for the Media Lake 2.0 knowledge bundle (OKF v0.2). Points readers to domain concepts and cross-cutting concepts, explains which statements are grounded Claims, and describes how the bundle stays current.
tags: [quickstart, okf, openwiki, documentation]
sources:
  - id: openwiki-source-e119253b3c3737247dc63f2a
    resource: repo://.openwikiignore
  - id: openwiki-source-4806e5d4e76035f90fa0ff4a
    resource: repo://tools/knowledge/gen_domain_concepts.js
  - id: openwiki-source-b1f9cedaffc75e44cfb95216
    resource: repo://tools/knowledge/knowledge.sh
  - id: openwiki-source-ef1d7f88a1501ebae5ef059b
    resource: repo://tools/knowledge/validate_okf.py
generated: { by: "openwiki/0.7.1", at: "2026-11-08T17:04:47.901Z" }
verified:
  - by: openwiki/0.7.1
    at: 2026-12-05T16:04:41.430Z
---

# Media Lake 2.0 — where knowledge lives

One bundle, one spec (OKF v0.2), one directory: `openwiki/`. Start at [index.md](index.md).

## What is where

This bundle has two homes: domain concepts and cross-cutting concepts.

| Need | Go to |
|---|---|
| What a domain does: its routes (AST-extracted, every route), events, tables, workers, invariants | [`domains/<domain>/concept.md`](domains/index.md) |
| Cross-cutting behaviour (API runtime, event-driven architecture, node middleware, provenance, frontend, tenancy) | [`concepts/`](concepts/index.md) |

Event contracts, runbooks and indexes (`openwiki/contracts/`, `openwiki/runbooks/`,
`openwiki/indexes/`) are kept by the knowledge tooling. They sit outside this OpenWiki bundle's
read boundary (`.openwikiignore`), so this page does not link to them.

## Route by task

| I want to… | Start here |
|---|---|
| Understand search: channels, weighting, plans, profiles, query building, the intent router | [Search domain](domains/search/overview.md) |
| Author, deploy or debug a pipeline: Step Functions generation, provisioning, triggers, async jobs, step failure, replay | [Pipelines domain](domains/pipelines/overview.md), then [Pipeline replay and playback](concepts/pipeline-replay-playback.md) and [Node error classes](concepts/error-classes.md) |
| Work on the entity graph: graph sync, identity resolution, lineage projection, entity embeddings | [Entities domain](domains/entities/overview.md), then [Entity graph contract](concepts/entity-graph.md) |
| Trace notification bridges, delivery, acknowledgement and routing | [Notifications domain](domains/notifications/overview.md), then [WebSocket transport](domains/websocket_transport/overview.md) |
| Operate the DLQ inbox and escalation, or the Neptune and OpenSearch consoles | [Platform ops domain](domains/platform_ops/overview.md) |
| Write or change a pipeline node in Python or JavaScript | [Node middleware](concepts/node-middleware.md), then [Nodes domain](domains/nodes/overview.md) |
| Add or change an API route | [API runtime](concepts/api-runtime.md), [Authentication and authorization](concepts/authentication-authorization.md), [Tenancy](concepts/tenancy.md) |
| Follow events between services | [Event-driven architecture](concepts/event-driven-architecture.md) |
| Find another domain (assets, schema, templates, tenants, …) | [Domain Services index](domains/index.md) |

## Two kinds of statement in one document

Most of a domain concept is narrative the knowledge tooling generates from the code (route tables,
events, tables; regions marked `<!-- generated:*:begin/end -->`) or that a person wrote and
verified against it (topical sections such as `## Deep dive`).

Each concept that OpenWiki has worked on also ends with a **`## Grounded claims`** section. Those
bullets are Claims: each is anchored to the executing lines in `openwiki/.claims/<same path>.json`
and rechecked by OpenWiki on `--update`. When the cited code changes, the claim goes stale,
`tools/knowledge/knowledge.sh check` reports it, and an agent with the OpenWiki integration
("update OpenWiki for this repository") re-authors it. Claims state what the code does *now*. Only the pages with a sidecar carry claims; the
rest of the bundle is verified by the knowledge tooling instead.

## How it stays current

- `tools/knowledge/knowledge.sh refresh` regenerates the code-derived regions; commit them with
  the change that made them necessary.
- `tools/knowledge/knowledge.sh check` fails on regeneration drift, prose that cites code that no
  longer exists, and Markdown outside the documentation homes. Run it before opening a pull
  request. See [`tools/knowledge/knowledge.sh`](../tools/knowledge/knowledge.sh).

## Rules that apply everywhere

- Document what the **executable control flow** does. Cite the lines that execute the behaviour,
  never a docstring or a commit message; if they disagree, the code wins and the discrepancy is noted.
- Never hand-edit generated regions, `openwiki/.claims/`, or `openwiki/.run.json`; regenerate or
  resubmit through OpenWiki instead. Commit a page's sidecar with the page; never commit `.run.json`.
- `validate_okf.py` enforces the bundle contract: a root index declaring `okf_version: "0.2"`, and
  `verified` entries carrying `by`/`at`. `gen_domain_concepts.js` refuses to overwrite a concept
  that contains hand-curated section markers unless `--force` is passed.
