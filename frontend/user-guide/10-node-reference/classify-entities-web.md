# Classify Entities with Web Search

`classify-entities-web` · latest **1.0.0** · runs as `lambda`

> Checks each named person and organisation in an analysis with AgentCore Web Search, then corrects its spelling and type and records the cited sources before entities are created.

Checks each named person and organisation in an interview analysis with Amazon Bedrock AgentCore Web Search, then corrects its spelling and type and records the cited sources before any entity is created.

It runs between `merge-onscreen-names` and `collect-entities` in the web-verified lower-third
pipeline. `collect-entities` and `materialize-entity-graph` are unchanged: the pipeline's collect
specs copy the fields this node writes into entity aliases and metadata.

### Contract

- **Input `analysis`:** the merged analysis. Its `items` (at `analysisPath` + `segmentsPath`)
  carry `participants[]`, `mentioned_people[]` and `on_screen_speakers[]`. A missing or non-object
  analysis is a wiring fault and fails the step; an empty `items` list passes through with status
  `skipped`.
- **Output `analysis`:** a copy of the input with the items rewritten in place, a
  `mentioned_organizations` list on every item, and one new key, `web_classification`. Every
  other key passes through unchanged.
- **Output `failure`:** only for a wiring fault (no analysis object, a parameter out of bounds).

### What is searched

One occurrence per participant name, participant affiliation, mentioned person and on-screen
speaker. Topics, locations and every other list are never read. A name that is empty or a speaker
label (`Speaker 1`, `spk_2`, `unknown`) is counted in `skipped_unnamed` and never searched.
Spellings that share a name or an alternate spelling (`name_as_spoken`, `name_on_screen`) form one
group, searched once as `<name> <affiliation or role>` (at most 200 characters, cut at a word).

Before searching, the node looks the name up in the Entity Service. An exactly matching person or
organisation (name or alias) that already carries `webClassification` and valid `webSources` is
reused when all such matches agree. A failed lookup is a cache miss: the name is searched.

### When a verdict is applied

Each verdict must pass, in order:

1. a valid shape (known id, verdict, `org_type`, a confidence between 0 and 1, a canonical name of
   at most 200 characters on one line);
2. not `ambiguous` or `not_found`;
3. a confidence of at least `minConfidence` (0.7);
4. at least one cited URL that the search returned for that name (titles and dates come from the
   search results, never from the model);
5. the rename guard: the canonical name shares a word of three or more letters with a spelling of
   the group, or is at least `minRenameSimilarity` (0.5) similar to one. A refusal is counted both
   in `kept` and in `kept_similarity`, so the threshold can be tuned after a real run.

Then, per occurrence:

| Slot | `person` | `organization` / `brand` |
|---|---|---|
| participant | rename | keep (`slot_not_allowed`) |
| affiliation | keep (`slot_not_allowed`) | rename the affiliation, set `affiliation_org_type` |
| mention | rename | move to `mentioned_organizations`, rename, set `web_org_type` |
| on-screen speaker | rename | move to `mentioned_organizations`, rename, set `web_org_type` |

A renamed occurrence gets `name_before_web` (the old spelling, which becomes an alias) and
`name_source: "web_search"`. Every applied occurrence gets `web_type`, `web_classification`,
`web_confidence`, `web_sources` (at most `maxSourcesPerEntity` `{url, title, publishedAt}`) and
`web_searched_at`; an affiliation gets the same fields with the `affiliation_` prefix. A brand is
an organisation with `web_org_type: "brand"`. A moved entry keeps every original field and gains
`moved_from`. `role` is never rewritten.

### A name card's organisation is locked
`merge-onscreen-names` writes `affiliation_source: "lower_third"` on an affiliation it took
from a person's name card, and keeps a spoken spelling it replaced as `affiliation_as_spoken`.
Such an affiliation is locked:
- its group is searched under the card's spelling, whatever the counts, and
  `affiliation_as_spoken` joins the group as an alternate spelling;
- an affiliation group that belongs to one named participant is searched with that person's name
  (`Dokk Solutions Karin Dahlin`); a group shared by several people keeps the bare name. This
  applies to every affiliation, locked or not;
- a verdict is applied only when its canonical name has the same letter-and-digit words as the
  card's spelling, a trailing legal form (`LLC`, `Inc`, `Ltd`, `Corp`, `Corporation`, `Co`, `PLC`,
  `GmbH`, `AG`, `SA`) aside. Otherwise the group is kept with reason `ocr_name_differs`, counted in
  `kept_ocr`, and nothing is written: its type and sources describe another body;
- the card's spelling takes the canonical name only when the two differ by letter case
  (`Dokk Solutions` → `DOKK Solutions`); otherwise it keeps its letters and gets the type and
  sources;
- an existing entity is reused only when its name or an alias is the card's spelling and its name
  is the same organisation.

A verdict whose own `reason` contains the word `uncertain`, `uncertainty` or `unclear` is not
applied (`uncertain_reason`, counted in `kept_uncertain`); `rejectUncertainVerdicts: false` turns
this off. Both counters are also counted in `kept`.

### A person's card name is locked, and blocked batches are recovered
- **Card names.** A participant with `name_source: "lower_third"` and
  `name_on_screen_verified: true` (from `merge-onscreen-names`) is name-locked. Its group is
  searched under that name, the classifier's `alternate_spellings` keep only its spellings
  (never the ASR one), and a person verdict is applied only when its title-free name is the same
  person or holds every word of the card name ("Kacie Boyle Brand" for "Kacie Brand"). Otherwise
  the group is `kept` / `card_name_differs` (`kept_card`). A locked name changes only its letter
  case. Unlocked spellings in the group (a mention "Haylee Ryons") take the card name in every
  outcome. Reuse goes only through the card name. `lockCardNames: false` turns the lock off
  for persons.
- **Titles and aliases.** A person verdict loses leading titles ("Sen. Ty Sutton" → "Tim
  Scott"), with the rules copied from `merge-onscreen-names`. `name_before_web` is not
  written when `name_as_spoken` or `name_on_screen` already holds it, nor
  `affiliation_before_web` when `affiliation_as_spoken` does.
- **Request size and WAF.** Result text and titles lose path-traversal syntax (`../`, `..\`,
  encoded forms, `etc/passwd`) when read (`snippets_neutralized`). Snippets are cut at a word to
  `snippetChars` (350) and batches packed under `maxRequestBytes` (8192); a group that alone is
  too big is shortened, then sent with titles and URLs only (`snippets_shortened`). A classifier
  call refused with 403 is retried as two halves, then each blocked half with titles and URLs
  only (`classifier_blocked`, `classified_from_titles`, outcome `evidence: titles`); still
  blocked is `classify_blocked`. `retryBlockedBatches: false` makes one attempt.
- **Status.** A run with any errored group reports `partial` and `errored_reasons`.
- **Spoken organisations.** Entries already in `mentioned_organizations` are verified in place,
  at most `maxOrganizationSearches` (12) per run after reuse, the most mentioned first; the rest
  are `over_cap` (`kept_cap`). A person verdict never makes one a person. A participant judged a
  company or brand, unless name-locked, loses that name (`name: null`, `name_before_web`,
  `web_outcome: slot_not_allowed`, `participants_unnamed`).
- **Doubt and mixed results.** The doubt rule also refuses "not necessarily", "may refer to",
  "cannot confirm", "same name", "homonym", "namesake" and similar phrases. When a verdict
  carries them (as `entity-web-classification-prompt` asks), `same_subject: false` is `kept` /
  `mixed_subjects` (`kept_mixed`) and URLs of `excluded_results` are never cited; a prompt
  without these fields skips both checks.

The WAF itself is platform-owned: an exception for `GenericLFI_BODY` on the Models and Prompts
routes is the durable fix and is left to the platform owner.

### Incomplete answers are asked again, and text answers are checked
Under a native structured-output contract a model can return a single placeholder verdict: no
usable id, confidence 0, no URL, an empty or one-letter reason. The node recognises such an answer and a group the answer left out, and sends those groups
again, together, in one more call (`retryIncompleteAnswers`, default true). A group still
unanswered ends `invalid_verdict`. The report counts `classifier_incomplete` and
`classified_on_retry`.

Entity Web Classification declares no output contract and answers as text, so the node checks
every verdict against the prompt's schema itself and drops an entry that breaks it. An
`output.object` from a prompt with a contract is read as an object. An applied `organization` verdict whose
`org_type` is `none` or absent writes `orgType` `other`.

The node also reads a text answer written as a bare array of verdicts (`[{…}]` instead of
`{"verdicts": [{…}]}`), which a model can return to the re-ask of a one-candidate batch.
The array must hold one to ten objects, and each is checked as above.

### Failures

The step succeeds in every case except a wiring fault.

| Condition | Effect | Report |
|---|---|---|
| Entity lookup fails | name searched | `lookup_errors` +1, WARNING |
| Search `ValidationException`, throttling, service error, timeout | name kept | `errored`, `search_error`, WARNING |
| `AccessDeniedException`, `ResourceNotFoundException`, or an SDK without `invoke_web_search` | no further search in the run, every unsearched name kept | `errored`, `web_search_unavailable`; `status: degraded`; one ERROR naming the remedy |
| No search results | name kept, no classifier call | `kept`, `no_results` |
| No Models Service client | nothing searched, names kept | `errored`, `classify_error`; `status: degraded`, `models_unavailable`; one ERROR |
| Classifier call fails | that batch kept | `errored`, `classify_error`, WARNING |
| Classifier call refused with 403 | halves, then titles only | `classifier_blocked`; still blocked: `errored`, `classify_blocked`; one WARNING per blocked call |
| Any group errored | — | `status: partial`, `errored_reasons` |
| Unparseable answer or a schema violation on an entry | that entry kept | `errored`, `invalid_verdict`, WARNING |
| Time budget (`timeBudgetSeconds`) exceeded | remaining names kept | `errored`, `time_budget`, one WARNING |

The first search runs alone, so a configuration fault costs exactly one call.

### Report

`web_classification` carries `status`, `degraded_reason`, the group counters `groups`,
`searched`, `reused`, `kept`, `kept_similarity`, `kept_ocr` and `kept_uncertain`,
`errored`, the occurrence counters `renamed`,
`retyped`, `confirmed`, `skipped_unnamed`, plus `lookup_errors`, `classifier_calls`,
`searched_at`, `model`, `prompt_id`, and at most 200 `outcomes` (group, name, slots, query,
outcome, reason, verdict, confidence, canonical name, cited URLs) with `outcomes_truncated`. The
INFO log `CLASSIFY_ENTITIES_WEB_COMPLETED` carries the counters only, never names, queries or
URLs.

### Acceptable use

Search-result text is held in memory and sent to the classifier, then dropped. It is never written
to the analysis, the node output, an entity or a log. The step's recorded calls (`calls.json`)
keep each search and classifier call with every result text replaced by its length. What is
stored is citation: at most three
`{url, title, publishedAt}` per name, the verdict and its confidence, and the queries and URLs in
the node output. An account that turns on Bedrock model-invocation logging would log the
extracts with the classifier request.

### IAM and runtime

The pipeline role gets `bedrock-agentcore:InvokeWebSearch` on
`arn:aws:bedrock-agentcore:<region>:aws:tool/web-search.v1` only when the pipeline contains this
node, and the pipeline permissions boundary allows the same action and resource. The node uses the
boto3 from the shared-utilities layer (1.44.0 or later); with an older SDK it reports
`sdk_missing_operation` until the layers are redeployed. Web search allows 10 requests per second
per account and Region; `searchConcurrency` (2) bounds one run's share and the client retries
throttling adaptively.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The merged interview analysis whose items carry participants, mentioned_people and on_screen_speakers. Typically merge-onscreen-names' output. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The same analysis with names, list membership and web fields rewritten, plus a web_classification report. Feed to collect-entities. |
| `failure` |  | Emitted on a wiring fault only: no analysis object at analysisPath, or a parameter out of bounds. Web search and classifier failures never fail the step. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `analysisPath` | Analysis Path | `text` | config | `` |  | Dot-path into the input to the analysis object. Empty for the input root, which is what merge-onscreen-names emits. |
| `segmentsPath` | Items Path | `text` | config | `items` |  | Path within the analysis to the list of items. |
| `participantsPath` | Participants Field | `text` | config | `participants` |  | Field on each item holding the speakers. A speaker is renamed only on a person verdict. |
| `mentionsPath` | Mentions Field | `text` | config | `mentioned_people` |  | Field on each item holding the people named in speech. An entry judged an organisation or brand moves to the mentioned organisations list. |
| `onScreenPath` | On-Screen Speakers Field | `text` | config | `on_screen_speakers` |  | Field on each item holding the captioned non-participants. Treated like a mention. |
| `affiliationField` | Affiliation Field | `text` | config | `affiliation` |  | Field on each speaker holding the speaker's organisation. Renamed only on an organisation or brand verdict. |
| `mentionedOrganizationsPath` | Mentioned Organisations Field | `text` | config | `mentioned_organizations` |  | Field written on each item with the mentions and on-screen names judged organisations or brands. |
| `model` | Classifier Model | `model_reference` | config |  |  | Model that classifies the search results. Pick an alias or an onboarded provider model; the Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Classification Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | Prompt that classifies the candidates, normally Entity Web Classification. The node supplies the candidates variable itself. A text answer is checked against the verdict schema; a prompt with a contract answers as a contract-checked object. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `8000` |  | Maximum tokens per classifier call, thinking included. A batch of five needs about 1,500 answer tokens; the rest is room for thinking. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `low` |  | How much the classifier may think before it answers, sent as input.reasoning.effort. None sends no reasoning setting. No temperature is ever sent. |
| `maxResults` | Results per Search | `number (integer)` | config | `5` |  | Search results requested for each name. |
| `classifyBatchSize` | Names per Classifier Call | `number (integer)` | config | `5` |  | Names sent to the classifier in one call. Keeps each inline call well under the 29-second API Gateway limit. |
| `searchConcurrency` | Parallel Searches | `number (integer)` | config | `2` |  | Searches run at once. Web search allows 10 requests per second per account and Region, shared by every pipeline. |
| `minConfidence` | Minimum Confidence | `number` | config | `0.7` |  | A verdict whose confidence is below this keeps the extracted name. |
| `minRenameSimilarity` | Minimum Rename Similarity | `number` | config | `0.5` |  | A rename must share a word of three or more letters with a spelling of the name, or be at least this similar to one; otherwise the name is kept and counted as kept_similarity. |
| `maxSourcesPerEntity` | Sources per Name | `number (integer)` | config | `3` |  | Cited search results kept on each corrected name. |
| `reuseExistingVerdicts` | Reuse Existing Verdicts | `boolean` | config | `true` |  | Before searching a name, look it up in the Entity Service and reuse the web verdict an exactly matching entity already carries. |
| `rejectUncertainVerdicts` | Reject Uncertain Verdicts | `boolean` | config | `true` |  | Do not apply a verdict whose own reason doubts the match (uncertain, unclear, not necessarily, may refer to, cannot confirm, same-name, homonym, ...). False applies it when it passes the other checks. |
| `lockCardNames` | Lock Card Names | `boolean` | config | `true` |  | A participant name from a verified name card (name_source lower_third, name_on_screen_verified) keeps its letters: the group is searched under it, the classifier sees only its spellings, a person verdict naming someone else is kept (card_name_differs) and only a letter-case change is applied. False lets a person verdict re-spell the card name. |
| `retryBlockedBatches` | Retry Blocked Batches | `boolean` | config | `true` |  | On a 403 (a WAF block), retry the batch once as two halves, then each blocked half with titles and URLs only. False makes one attempt. |
| `retryIncompleteAnswers` | Retry Incomplete Answers | `boolean` | config | `true` |  | When an answer leaves groups unanswered (no verdict with their id, or a placeholder: a reason with fewer than two words, confidence 0, no URL), ask for those groups once more in one call. What is still unanswered ends invalid_verdict. False reads the first answer only. |
| `snippetChars` | Snippet Characters | `number (integer)` | config | `350` |  | Characters of each result's text sent to the classifier, cut at a word boundary after path-traversal syntax is removed. 0 sends titles and URLs only. |
| `maxRequestBytes` | Max Request Bytes | `number (integer)` | config | `8192` |  | Largest classifier request body. Batches are packed under it (a 768-byte reserve is kept for the client); below 8192 the WAF inspects the whole body and SizeRestrictions_BODY never fires. |
| `maxOrganizationSearches` | Max Spoken Organisation Searches | `number (integer)` | config | `12` |  | Spoken organisations (mentioned_organizations only) searched per run, most mentioned first, after reuse. The rest are kept unverified (over_cap). 0 turns their verification off. |
| `timeBudgetSeconds` | Time Budget (seconds) | `number (integer)` | config | `480` |  | Wall-clock budget for lookups, searches and classification. Names not reached in time keep their extracted value. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Checks each named person and organisation in an analysis with AgentCore Web |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
