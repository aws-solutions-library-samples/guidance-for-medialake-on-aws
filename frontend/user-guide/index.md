---
verified_commit: 4f2318b56
verified_date: 2026-09-20
---

# The Media Lake user guide

This guide is for everyone who uses Media Lake: people who bring media in and find
it again, people who review it, people who build the pipelines that process it, and
the administrators who set it all up. Start with [Getting started](11-getting-started.md)
if you have just signed in.

Every chapter opens with the task you are trying to accomplish and ends with **When
it goes wrong**. The **?** in the top bar searches the whole guide and opens the
chapters for the page you are on.

## Part 1 — Using Media Lake

- [Getting started](11-getting-started.md) — the welcome, guided tours, setup checklists, sample data, and where help lives
- [Assets](12-assets.md) — browsing, selecting, the asset detail page, metadata, versions and the asset bin
- [Search](13-search.md) — keyword and semantic search, scope, filters, sorting and saved searches
- [Collections](14-collections.md) — nested collections, items, rules, sharing with inheritance, types and covers
- [Entities and schema](15-entities-and-schema.md) — people, places and other entities; metadata blocks and fields
- [Content reviews](16-review.md) — requesting, deciding and organising reviews
- [Video editor](17-video-editor.md) — cutting a sequence from video assets
- [The assistant and agents](18-assistant-and-agents.md) — the chat assistant, agents, skills, prompts, AI models, and using Media Lake from Claude or Amazon Quick

## Part 2 — Building pipelines

1. [Orientation](01-orientation.md) — what a pipeline is, where things live in the app, and the states a pipeline moves through
2. [Your first pipeline, from a template](02-first-pipeline.md) — import the learning pack and run it on an image
3. [Understanding nodes](03-understanding-nodes.md) — what a node is to you, and how to choose a version
4. [Building on the canvas](04-canvas.md) — palette, ports and edges, compact view, settings and the reference picker, variables, saving, Test Pipeline, the AI assistant
   - [Blocks](04a-blocks.md) — saved groups of nodes: dropping and connecting them, collapsing, presets, editing
5. [Referencing data between nodes](05-referencing-data.md) — the three syntaxes you will meet, and the errors they can produce
6. [Triggers](06-triggers.md) — the eight ways a pipeline can start
7. [Connecting pipelines together](07-connecting-pipelines.md) — by artifact, by event, and as parent and child
8. [Deploying](08-deploying.md) — what Deploy does, what can go wrong, and what moves on its own afterwards
9. [Running and watching](09-running.md) — executions, replay, lineage, finding what failed

- [Templates](19-templates.md) — the catalog, importing, bindings and conflicts, and import jobs

If you only read one chapter of this part, read [Referencing data between
nodes](05-referencing-data.md): it explains the one thing the interface cannot show
you.

## Part 3 — Administration

- [Storage and integrations](20-storage-and-integrations.md) — connectors, sync and monitoring; service credentials
- [Users, teams and permissions](21-users-teams-permissions.md) — inviting people, teams, permission sets, the activity log
- [Workspace settings](22-workspace-settings.md) — general, appearance and branding, API keys, search profiles, entity views
- [Platform administration](23-platform-administration.md) — tenants, defaults, regions, delegation, observability, audit and cost

## Reference

- [Node reference](10-node-reference/index.md) — every node, generated from the catalog
- [Troubleshooting](24-troubleshooting.md) — symptoms, by area, and where each is explained

## About this guide

Everything here describes the product as it runs. The banner at the top of this
page names the commit and date the pipeline chapters (Part 2) were last walked
through on a live deployment; the other parts are written from the product's own
screens and messages. If a screen does not match what you read, the guide is what
needs fixing — [tell us](app:/help/index#about-this-guide) rather than working around it.

The node reference is generated from the same files the catalog is built from, so
it cannot drift from what you see in the palette.
