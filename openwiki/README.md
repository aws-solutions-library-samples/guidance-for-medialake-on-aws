---
type: Reference
title: Media Lake OKF bundle guide
description: Entry points, trust semantics, generation commands, validation gates, and editing rules for
  the Media Lake OKF v0.2 bundle.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-04T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
---
# Media Lake Open Knowledge Format bundle

**Start at [`index.md`](./index.md).** This directory is an OKF v0.2 knowledge bundle and the
source of truth for durable Media Lake system knowledge. `AGENTS.md` remains authoritative for
agent operating rules.

The bundle is the repository's one documentation home; documents that must stay beside their code are listed
in the [documentation map](indexes/documentation-map.md), and `tools/knowledge/doc_placement.py`
fails `knowledge.sh check` on Markdown anywhere else. If another prose source disagrees with
`openwiki/`, use `openwiki/` for system facts and report the discrepancy.

## Trust and provenance

Every concept uses the OKF v0.2 fields defined in [`SCHEMA.md`](./SCHEMA.md):

* `sources` names the code, configuration, or JSON Schema used to derive the concept. Relative
  resources resolve from the containing concept file, exactly as OKF v0.2 specifies; the source
  validator and quality audit both enforce that behavior.
* `generated.by` and `generated.at` identify the producer and last meaningful content change.
* `verified` records independent checks. `process:*` verification is **machine-confirmed**;
  only a `human:<id>` entry raises the OKF trust tier to **human-reviewed**.
* `status` is the lifecycle state (`draft`, `stable`, or `deprecated`), not a trust verdict.
* `provenance.extracted` is a bundle extension recording specific code-derived facts.

Interpretation is explicitly labeled and is not a runtime contract. The `stable` lifecycle label
does not mean every statement was re-verified; check consequential details against the code.

## Layout

```text
openwiki/
├── index.md                    # root OKF index; declares okf_version: "0.2"
├── README.md / SCHEMA.md       # maintenance guide and documentation standard
├── concepts/                   # cross-service architecture and common patterns
├── domains/<service>/          # overview.md and topic pages (standard layout), or concept.md
├── contracts/                  # EventBridge contracts with schema-valid examples
├── integrations/               # cross-service flows
├── runbooks/                   # operational procedures
└── indexes/                    # generated indexes, documentation map, known issues
```

## Generated sections

Do not hand-edit text between generated marker comments.

### API resources

`tools/knowledge/gen_api_docs.py` AST-extracts every unique Python route and parses the TypeScript
Models router. Coverage is every decorated/registered route in every service; `audit_okf_quality.py` prints the live count and fails `knowledge.sh check` on any drift. Each service concept contains:

* resource-grouped route tables;
* path, query, and body inputs;
* an HTTP request example and a response example for every route;
* Pydantic/Zod contract names and source paths;
* literal, conditional, dynamic, or delegated status/response semantics without inventing fields.

```bash
uv run --python 3.13 python tools/knowledge/gen_api_docs.py
```

### Event payload examples

`tools/knowledge/gen_payload_examples.py` resolves local JSON Schema references, emits a minimal
required-field EventBridge payload, validates it under Draft 2020-12, and injects the same validated
`detail` into the producing domain concept. Coverage is every schema under `contracts/events/`; `refresh_contract_facts.py --check` fails `knowledge.sh check` when a doc disagrees with its schema.

```bash
uv run --python 3.13 --with jsonschema python tools/knowledge/gen_payload_examples.py
```

### Indexes

Regenerate directory/root indexes after changing titles or descriptions:

```bash
uv run --python 3.13 --with pyyaml python tools/knowledge/generate_okf_indexes.py
```

## Validation and review gates

One entrypoint runs every knowledge check:

```bash
tools/knowledge/knowledge.sh check     # read-only: regenerate, require a no-op, validate, recheck claims
tools/knowledge/knowledge.sh refresh   # regenerate the code-derived regions, then validate
tools/knowledge/knowledge.sh claims    # OpenWiki claims recheck only
```

Run `tools/knowledge/knowledge.sh check` before opening a pull request; a reviewer expects it to
pass. Its parts, each runnable on its own:

| Tool | Enforces |
|---|---|
| `gen_api_docs.py`, `gen_payload_examples.py`, `refresh_structural_facts.py`, `refresh_contract_facts.py`, `generate_okf_indexes.py` | code-derived regions match the code: `check` re-runs them and requires an empty `openwiki` diff |
| `validate_okf.py` | OKF v0.2 frontmatter and extension invariants |
| `check_source_refs.py` | every `sources[].resource` / file target exists |
| `audit_okf_quality.py` | Markdown, graph, API parity, descriptions, payload examples, and the [documentation standard](SCHEMA.md) for pages in the standard layout (`doc_standard.py`) |
| `check_mermaid.mjs` | every Mermaid diagram parses with Mermaid's own parser (`npm ci` in `tools/knowledge` first) |
| `check_prose_refs.py` | paths, line anchors and routes named in prose exist (identifiers warn; `--strict` fails) |
| `openwiki_claims_check.mjs` | no stale OpenWiki claim (`KNOWLEDGE_CLAIMS_MODE=warn` downgrades staleness to a warning), and every page has committed, version-matching claims (always fails). Needs `openwiki` on PATH (`npm install -g openwiki@0.7.1`): without it `check` fails, unless `KNOWLEDGE_REQUIRE_OPENWIKI=0`, which skips the claims and says so in the summary |

Also run `node tools/knowledge/test_merge_area_graphs.js` after Graphify merger changes and
`git diff --check` before committing. Python tools run under
`uv run --python 3.13 --with pyyaml [--with jsonschema] python ...`.

## Editing rules

* Verify every factual change against executable code, configuration, or enforceable schema.
* Keep judgments explicitly labeled; never convert an inference into a runtime claim.
* Update `generated` on meaningful content changes and append `verified` only after that check ran.
* Preserve generated markers; change the generator, then regenerate.
* Add architectural decisions to the relevant concept/domain/integration. This bundle has no ADR
  category.
* Regenerate indexes when frontmatter summaries change.

## Grounded claims (OpenWiki)

Since 2026-10-09 the bundle *is* the OpenWiki wiki: one directory, one graph. Each concept that
OpenWiki has worked on ends in a `## Grounded claims` section whose bullets are Claims carrying
`repo://path#Lstart-Lend` evidence. OpenWiki (0.7.1, OKF v0.2) hashes each cited range plus its
surrounding context into `openwiki/.claims/<same path>.json` and, on `--update`, rechecks every
hash before deciding whether any page needs work. Only pages with a sidecar are OpenWiki's; the
rest of the bundle is verified by the tooling below, and `.openwikiignore` keeps OpenWiki from
treating those documents as source material.

Evidence ranges are validated at submit (a non-existent range is rejected).

Operating model:
- **Refresh**: after changing code or docs, run `tools/knowledge/knowledge.sh refresh` to
  regenerate the code-derived regions, and commit the regenerated files with the change that made
  them necessary.
- **Check**: run `tools/knowledge/knowledge.sh check` before opening a pull request. Every
  generated region must be a no-op against the code, all validators and the prose reference check
  must pass, and no OpenWiki claim may be stale (set `KNOWLEDGE_CLAIMS_MODE=warn` to report stale
  claims without failing). It needs no model and no credentials.
- **Stale claims**: re-author them with an agent that has the OpenWiki integration ("update
  OpenWiki for this repository"), and commit the page together with its `openwiki/.claims/` file.
- Authoring rule for claims: cite the lines that **execute** the behaviour, never the
  docstring; if they disagree, claim the code (see [`INSTRUCTIONS.md`](./INSTRUCTIONS.md)).

## Keeping prose current

The API tables regenerate; the prose does not. When a change alters behaviour, update the prose of
every affected domain concept in the same pull request, grounded in the changed code, and bump its
`verified` entry. When you search the code to confirm a claim, strip comments first so a docstring
cannot stand in for the behaviour.

## Regeneration safety

`tools/knowledge/gen_domain_concepts.js` is a **bootstrap** generator: domain concept files
carry hand-appended `## Deep dive`, `## Domain review`, and `## Pattern anatomy` sections it
does not produce. It refuses to overwrite any such file unless `--force` is passed. The
API-block (`gen_api_docs.py`) and payload-example generators are marker-scoped and safe to
re-run at any time.
