---
type: Reference
title: Documentation standard
description: The frontmatter contract every page carries and the structure, writing rules and
  diagrams every domain's documentation follows.
status: stable
---

# Documentation standard

This bundle conforms to **OKF v0.2**
(https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md).
`tools/knowledge/validate_okf.py` enforces conformance and the invariants below;
`tools/knowledge/check_source_refs.py` verifies that every relative `sources[].resource`
resolves to a file in the repository; `tools/knowledge/audit_okf_quality.py` checks formatting,
links, API coverage, required sections and the writing rules.

## Frontmatter

| Field | Required | Use |
|---|---|---|
| `type` | Yes | One of the page types in [Page types](#page-types). |
| `title` | Yes | Display name. |
| `description` | Yes | One sentence, ending with a full stop. Drives the generated `index.md` entries. |
| `status` | No | `draft`, `stable` or `deprecated`. Absent means `stable`. |
| `sources` | Yes for domain pages | The files the page describes, each `{ id, title, resource }`. `resource` is relative to the page, or starts with `/` for the bundle root. |
| `id` | No | Stable cross-reference key, unique in the bundle (kebab-case). |
| `owners` | No | Owning team identifiers. |
| `resource_refs` | No | Non-file resources such as `stack:AssetServiceStack`. Recorded, not checked on disk. |
| `relationships` | No | Typed edges `{ type, target, note }`. `target` is an `id` or a repository path. |
| `provenance.extracted` | Generated | Counts that `refresh_structural_facts.py` derives from code. Never edited by hand. |

`index.md` (one per directory) is reserved: `generate_okf_indexes.py` writes
it, and only the root `index.md` carries frontmatter (`okf_version: "0.2"`).

`generated` and `verified` are accepted for compatibility but are not used: a page does not record
which tool or person wrote it. Authorship is in version control.

## Page types

| Type | Use |
|---|---|
| `Domain Overview` | The landing page of one domain: `domains/<domain>/overview.md`. |
| `Domain Topic` | One area of a domain that outgrew the overview, for example `domains/assets/lifecycle.md`. |
| `Domain Reference` | A generated reference page of one domain: `api.md`, `events.md`, `architecture.md`. |
| `Platform Concept` | A cross-domain concept in `concepts/`. |
| `Event Contract` | One event schema in `contracts/`, generated from `contracts/events/`. |
| `Integration` | An integration between domains or with an external system, in `integrations/`. |
| `Runbook` | An operating procedure in `runbooks/`. |
| `Reference` | A bundle-level reference page, such as this one. |
| `Concept` | A bundle-level vocabulary page, such as the glossary or the error classes. |
| `Quickstart` | The bundle's starting page for a new reader. |
| `Known Issue` | One known problem with its symptoms and workaround, in `indexes/`. |
| `Domain Service` | The single-page layout that predates this standard. Accepted until each domain is migrated. |

## Domain documentation

Every backend domain has a directory `domains/<domain>/`. The same rules apply to every domain,
from a service with two routes to one with a hundred.

### Pages

| Page | Required | Written by | Contents |
|---|---|---|---|
| `overview.md` | Every domain | Hand | The sections in [Overview sections](#overview-sections), in that order. |
| `api.md` | Every domain with HTTP routes | `gen_api_docs.py` | The route reference. |
| `events.md` | Every domain that emits or consumes events | Hand, plus `gen_payload_examples.py` | Emitted and consumed events, delivery guarantees, generated examples. |
| `architecture.md` | Every domain | Hand, plus `refresh_structural_facts.py` | Components, triggers, stores and code-derived facts. |
| Topic pages | When the split rule applies | Hand | One area each, in the [topic page](#topic-pages) structure. |

A small domain may keep everything except the generated reference in `overview.md`; `events.md`
and `architecture.md` then hold only their generated regions and a short introduction.

### Overview sections

`overview.md` has these level-2 sections, in this order. A section that does not apply stays,
with one sentence saying so and why, so that an absent behaviour is stated rather than implied.

1. **Purpose.** One paragraph: what the service is for.
2. **Responsibilities.** What the service owns, and what it does not own, with the service that
   does.
3. **Key concepts.** The domain's terms, each defined once. A term defined in
   [the glossary](concepts/index.md) is linked, not redefined.
4. **Architecture.** A `flowchart` of the service's components and data flow, and a summary that
   links to `architecture.md`.
5. **Data model.** What the service stores, its identifiers and keys, the relationships between
   records, where each record lives (DynamoDB, S3, OpenSearch, Neptune), retention and deletion,
   and which other services read it. An entity-relationship diagram when the service stores records. A service
   that stores nothing names the service that owns the data it uses.
6. **Interfaces.** Links to `api.md`, `events.md`, the service's error codes and the permissions
   its routes require.
7. **Configuration.** Deploy-time settings and runtime configuration keys, with defaults.
8. **Dependencies.** The services and AWS resources it calls, and the services that call it.
9. **Security and tenancy.** How tenants are isolated, what data is handled, encryption, and the
   IAM boundary.
10. **Limits.** Quotas, sizes, timeouts and their values.
11. **Operations.** Alarms, metrics and dashboards, with links to runbooks.
12. **Related.** Links to topic pages, concepts and other domains.

### Topic pages

A topic page has these level-2 sections, in this order. Sections that do not apply are left out.

1. **Overview.** What the topic covers, in one or two paragraphs.
2. **Rules and behaviour.** What the service does, stated as rules.
3. **States and transitions.** A `stateDiagram-v2` and a table, when the topic has a lifecycle.
4. **Interfaces.** The routes, events and records the topic uses, linked to `api.md` and `events.md`.
5. **Errors.** The error codes and failure modes, with the condition that produces each.
6. **Limits.** Quotas and sizes that apply to the topic.
7. **Related.** Links.

### Split rule

A topic moves out of `overview.md` into its own page when the overview would exceed 400 lines, or
when the topic alone exceeds 150 lines. A topic page that would exceed 400 lines is split again.

### Diagrams

Diagrams are Mermaid code blocks. GitHub and GitLab render them.

| Where | Diagram | Required |
|---|---|---|
| Overview, Architecture | Flowchart (Mermaid `flowchart`) | Every domain |
| Overview, Data model | Entity-relationship (Mermaid erDiagram) | Every domain that stores records |
| States and transitions | State diagram (Mermaid `stateDiagram-v2`) | Every lifecycle |
| Principal flows | Sequence diagram (Mermaid `sequenceDiagram`) | When a flow crosses three or more components |

Every diagram is followed by one sentence that states what it shows, so the page reads without a
renderer. `audit_okf_quality.py` parses every block and fails on a syntax error.

## Writing rules

- **Describe the present.** State what the code does now. No change history, dates, "now",
  "previously", "no longer" or "fixed". History is in version control and the changelog.
- **No internal references.** No requirement, story, plan, review, finding or session
  identifiers, no section numbers of other documents, no links to plans or reviews, and no
  environment, account or person names. Product identifiers stay: error codes, event names,
  permission names and configuration keys.
- **One home per fact.** Event schemas, error codes and the OpenAPI specifications are linked,
  not copied. A fact that two pages need lives on one and is linked from the other.
- **Formal register.** Complete sentences, present tense, active voice. Use the same term for the
  same thing on every page.
- **Examples use the shared test values.** Account IDs, Regions, prefixes, environments and
  resource names in examples are the placeholders defined for tests, never real values.
- **Generated regions are not edited.** Content between `<!-- generated:<kind>:begin -->` and
  `<!-- generated:<kind>:end -->` is rewritten by its generator.
- **Verify against code.** A statement describes the executing code, not a docstring or comment.
  `sources` lists the files a page was checked against.
