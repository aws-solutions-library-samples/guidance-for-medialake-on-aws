# Resolve Person Portrait

Finds a reusably-licensed portrait for a person entity and sets it as their key art. Resolves which person the entity is against Wikidata first — the item must be an instance of human, every distinctive word of the name must be accounted for, and two matching people is a refusal rather than a guess — and never searches any source for a name it could not pin to one human. It then tries up to nine sources in a fixed order of trust: Wikimedia Commons (the item's curated P18 image), Congress.gov (exact Bioguide lookup), the Smithsonian, the Library of Congress, NASA, Europeana, Openverse, DPLA and Flickr. Every result from a name search must name the person in its title, must not be a group, a street or institution named after them, a statue or a tribute, must not be dated outside their life, and needs at least one corroborating attribute. Licences are checked against an allowlist, aggregator claims against the original page, and the full credit and provenance are stored with the image. It can only ever fill an EMPTY slot: the key-art API refuses a pipeline that would replace art a person chose. A licence covers the photograph and not the subject, so personality and privacy rights remain the operator's responsibility.

## Inputs

- `upstream_result` — the triggering event or upstream output. An entity event supplies entity_id directly; otherwise set entityId or entityIdSourcePath.

## Outputs

- `portrait_resolved` (data) — `entity_id`, `applied` and `reason` on every run. When a portrait was written it adds `slot`, `identity` (`qid`, `label`, `stated`), `source` (provider, asset id, licence code, how rights were verified), `match`, `image`, `attempts` and the stored `art` record. When nothing was written — `already_present`, `human_choice`, an identity refusal such as `ambiguous`, or a source refusal such as `license_refused` — it carries the evidence instead: `identity.reason` and the `identity.considered` candidates, plus `rights`, `image` and `attempts` where the run got that far, so a review step needs no re-query. Every field is declared in the manifest's `output_schema` and held to the handler by the node's own tests.

Runs as `lambda`.
