# Classify Entities with Web Search
Checks each named person and organisation in an interview analysis with Amazon Bedrock AgentCore Web Search, then corrects its spelling and type and records the cited sources before any entity is created.

It runs between `merge-onscreen-names` and `collect-entities` in the web-verified lower-third
pipeline. `collect-entities` and `materialize-entity-graph` are unchanged: the pipeline's collect
specs copy the fields this node writes into entity aliases and metadata.

## Contract

- **Input `analysis`:** the merged analysis. Its `items` (at `analysisPath` + `segmentsPath`)
  carry `participants[]`, `mentioned_people[]` and `on_screen_speakers[]`. A missing or non-object
  analysis is a wiring fault and fails the step; an empty `items` list passes through with status
  `skipped`.
- **Output `analysis`:** a copy of the input with the items rewritten in place, a
  `mentioned_organizations` list on every item, and one new key, `web_classification`. Every
  other key passes through unchanged.
- **Output `failure`:** only for a wiring fault (no analysis object, a parameter out of bounds).

## What is searched

One occurrence per participant name, participant affiliation, mentioned person and on-screen
speaker. Topics, locations and every other list are never read. A name that is empty or a speaker
label (`Speaker 1`, `spk_2`, `unknown`) is counted in `skipped_unnamed` and never searched.
Spellings that share a name or an alternate spelling (`name_as_spoken`, `name_on_screen`) form one
group, searched once as `<name> <affiliation or role>` (at most 200 characters, cut at a word).

Before searching, the node looks the name up in the Entity Service. An exactly matching person or
organisation (name or alias) that already carries `webClassification` and valid `webSources` is
reused when all such matches agree. A failed lookup is a cache miss: the name is searched.

## When a verdict is applied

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

## A name card's organisation is locked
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

## A person's card name is locked, and blocked batches are recovered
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

## Incomplete answers are asked again, and text answers are checked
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

## Failures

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

## Report

`web_classification` carries `status`, `degraded_reason`, the group counters `groups`,
`searched`, `reused`, `kept`, `kept_similarity`, `kept_ocr` and `kept_uncertain`,
`errored`, the occurrence counters `renamed`,
`retyped`, `confirmed`, `skipped_unnamed`, plus `lookup_errors`, `classifier_calls`,
`searched_at`, `model`, `prompt_id`, and at most 200 `outcomes` (group, name, slots, query,
outcome, reason, verdict, confidence, canonical name, cited URLs) with `outcomes_truncated`. The
INFO log `CLASSIFY_ENTITIES_WEB_COMPLETED` carries the counters only, never names, queries or
URLs.

## Acceptable use

Search-result text is held in memory and sent to the classifier, then dropped. It is never written
to the analysis, the node output, an entity or a log. The step's recorded calls (`calls.json`)
keep each search and classifier call with every result text replaced by its length. What is
stored is citation: at most three
`{url, title, publishedAt}` per name, the verdict and its confidence, and the queries and URLs in
the node output. An account that turns on Bedrock model-invocation logging would log the
extracts with the classifier request.

## IAM and runtime

The pipeline role gets `bedrock-agentcore:InvokeWebSearch` on
`arn:aws:bedrock-agentcore:<region>:aws:tool/web-search.v1` only when the pipeline contains this
node, and the pipeline permissions boundary allows the same action and resource. The node uses the
boto3 from the shared-utilities layer (1.44.0 or later); with an older SDK it reports
`sdk_missing_operation` until the layers are redeployed. Web search allows 10 requests per second
per account and Region; `searchConcurrency` (2) bounds one run's share and the client retries
throttling adaptively.
