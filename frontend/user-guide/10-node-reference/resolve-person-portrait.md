# Resolve Person Portrait

`resolve-person-portrait` · latest **1.0.0** · runs as `lambda`

> Finds a reusably-licensed portrait for a person entity and sets it as their key art.

Finds a reusably-licensed portrait for a person entity and sets it as their key art. Resolves which person the entity is against Wikidata first — the item must be an instance of human, every distinctive word of the name must be accounted for, and two matching people is a refusal rather than a guess — and never searches any source for a name it could not pin to one human. It then tries up to nine sources in a fixed order of trust: Wikimedia Commons (the item's curated P18 image), Congress.gov (exact Bioguide lookup), the Smithsonian, the Library of Congress, NASA, Europeana, Openverse, DPLA and Flickr. Every result from a name search must name the person in its title, must not be a group, a street or institution named after them, a statue or a tribute, must not be dated outside their life, and needs at least one corroborating attribute. Licences are checked against an allowlist, aggregator claims against the original page, and the full credit and provenance are stored with the image. It can only ever fill an EMPTY slot: the key-art API refuses a pipeline that would replace art a person chose. A licence covers the photograph and not the subject, so personality and privacy rights remain the operator's responsibility.

### Inputs

- `upstream_result` — the triggering event or upstream output. An entity event supplies entity_id directly; otherwise set entityId or entityIdSourcePath.

### Outputs

- `portrait_resolved` (data) — `entity_id`, `applied` and `reason` on every run. When a portrait was written it adds `slot`, `identity` (`qid`, `label`, `stated`), `source` (provider, asset id, licence code, how rights were verified), `match`, `image`, `attempts` and the stored `art` record. When nothing was written — `already_present`, `human_choice`, an identity refusal such as `ambiguous`, or a source refusal such as `license_refused` — it carries the evidence instead: `identity.reason` and the `identity.considered` candidates, plus `rights`, `image` and `attempts` where the run got that far, so a review step needs no re-query. Every field is declared in the manifest's `output_schema` and held to the handler by the node's own tests.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | The triggering event or upstream output. An entity event supplies entity_id directly; otherwise set entityId or entityIdSourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `portrait_resolved` |  | The outcome for one person entity: entity_id, applied and reason. When nothing was written it carries the identity, rights and image evidence that was considered, so a review step needs no re-query. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entityId` | Entity ID | `text` | config |  |  | Portray a specific entity. Leave empty when triggered by an entity event, which carries the id. |
| `entityIdSourcePath` | Entity ID Source Path | `text` | config |  |  | Dot path to the entity id in the upstream payload (e.g. detail.entity_id). |
| `slot` | Art Slot | `select` | config | `poster` |  | Which presentation slot to fill. Poster (2:3) is what an entity card and detail header use. |
| `providers` | Sources | `multiselect` | config |  |  | Which sources to try. The ORDER is fixed and cannot be changed here: sources whose rights are first-party and whose identity can be asserted by an authority come before aggregators whose licence claims must be checked against someone else's page. Leave empty to try all. Sources marked 'needs API key' are skipped until an integration is bound below. Flickr's API is licensed for noncommercial use; commercial use needs an agreement with Flickr. |
| `allowedLicenses` | Allowed Licences | `multiselect` | config |  |  | Licence and rights codes that may be republished. Leave empty for the default set: public domain, Public Domain Mark, CC0, CC BY and CC BY-SA at every version, plus three rights DETERMINATIONS that are not licences — a US federal government work (NASA, the Senate Historical Office), rightsstatements.org No Copyright – United States, and an institution's 'no known restrictions' (the Library of Congress, Flickr Commons). The last three are US-only or an absence of known claims; remove them to silence the sources that depend on them. NonCommercial and NoDerivatives are absent deliberately. Adding a code is a legal decision, not a configuration preference. |
| `requireNameAgreement` | Require Name Agreement | `boolean` | config | `true` |  | Refuse a Wikidata item unless every distinctive word of the entity's name appears in its label or aliases. Stricter than the equivalent gate for places, and deliberately: one shared word is the NORM among human names — Grace Hopper and Grace Kelly share "grace" — so it is not evidence. Middle names and initials still pass, because the label may carry more words than the name. Turn this off only alongside a stated wikidata: external id, which answers the question outright. |
| `skipIfArtPresent` | Skip If Art Present | `boolean` | config | `true` |  | Leave an entity alone when the slot is already filled, before making any external request. The trigger is at-least-once, so replays land here constantly. The key-art API independently refuses to replace a person's own choice, so turning this off changes cost, not safety. |
| `searchLimit` | Search Candidates | `number` | config | `5` |  | How many Wikidata candidates to consider. Raising it finds people whose name is common but also makes an ambiguous refusal more likely, which is the safer direction. |
| `maxResultsPerProvider` | Results Per Source | `number` | config | `20` |  | How many results to ask each source for. Every result passes the same identity and rights gates; only the best few are downloaded. |
| `thumbWidth` | Requested Width | `number` | config | `800` |  | Width to request from Commons, in pixels. A REQUEST, not a guarantee: Commons serves the next permitted standard width up and then reports the width you asked for, so the bytes are typically wider. Presentation art is capped at 2 MiB and 4096px, and an image over either is refused with a reason rather than stored. |
| `requestTimeout` | Request Timeout (s) | `number` | config | `15` |  | Per-request timeout for Wikidata and Commons calls. Rate-limited and 5xx responses are retried with backoff; exhausting the retries fails the run rather than reporting that no portrait exists. |
| `searchBudgetSeconds` | Search Budget (s) | `number` | config | `150` |  | Wall-clock budget for the whole search across every source. Sources not reached in time are reported as such, and the run fails rather than claiming no portrait exists. |
| `congressIntegration` | Congress.gov API key | `integration_reference` | config |  |  | An api.data.gov key for Congress.gov (the same key works for the Smithsonian). Sent only to api.congress.gov. Stored as an integration and read at run time; never kept in node configuration. |
| `smithsonianIntegration` | Smithsonian API key | `integration_reference` | config |  |  | An api.data.gov key for Smithsonian Open Access. Sent only to api.si.edu. Stored as an integration and read at run time; never kept in node configuration. |
| `europeanaIntegration` | Europeana API key | `integration_reference` | config |  |  | A Europeana API key. Sent only to api.europeana.eu. Stored as an integration and read at run time; never kept in node configuration. |
| `dplaIntegration` | DPLA API key | `integration_reference` | config |  |  | A Digital Public Library of America API key (issued by email). Sent only to api.dp.la. Stored as an integration and read at run time; never kept in node configuration. |
| `flickrIntegration` | Flickr API key | `integration_reference` | config |  |  | A Flickr API key. Flickr's API terms permit noncommercial use; commercial use needs an agreement with Flickr. Sent only to www.flickr.com. Stored as an integration and read at run time; never kept in node configuration. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Finds a reusably-licensed portrait for a person entity and sets it as their |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
