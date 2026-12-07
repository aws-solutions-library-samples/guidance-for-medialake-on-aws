# OpenWiki brief for Media Lake 2.0

## System of record

`openwiki/` is the existing Open Knowledge Format v0.2 bundle for this repository and remains the
**system of record**. It contains:

- one domain concept per backend service (`openwiki/domains/*/concept.md`) with generator-owned API tables
  (`<!-- generated:api:begin/end -->`, every route AST-extracted from route decorators) and
  hand-curated deep-dive / review / "changes since" sections;
- one event contract per schema (`openwiki/contracts/`) generated from `contracts/events/*.schema.json` with
  schema-validated examples;
- cross-cutting concepts (`openwiki/concepts/`) and operational runbooks (`openwiki/runbooks/`).

**Do not duplicate, summarise, or contradict `openwiki/` content.** Read it as the authoritative
description of intended behaviour, then verify against code.

## What OpenWiki pages are for

OpenWiki pages under `openwiki/` are the **Grounded Claims layer**: concise factual pages whose
material propositions carry `repo://path#Lstart-Lend` evidence so that `openwiki --update` can
detect when the code under a claim changes. Prefer one page per backend domain mirroring
`openwiki/domains/<domain>/`, plus one for the node middleware layers and one for the frontend
realtime/API client. Each page should link to its `openwiki` counterpart.

## Skepticism rule (non-negotiable)

Docstrings, comments and module headers in this repository have repeatedly described behaviour
the code does not implement. A claim may only assert what the **executable control flow** does.
Cite the lines that execute the behaviour, not the lines that describe it. If a docstring and the code disagree, claim the
code and note the discrepancy.

## Scope for the pilot

Start with the `search` domain (`backend/src/search`), then `pipelines`, then `entities`.
Do not attempt full-repository coverage in the pilot run.

## Never touch

- Anything under `openwiki/`, `tools/knowledge/`, `contracts/`.
- Generated regions in any file.
