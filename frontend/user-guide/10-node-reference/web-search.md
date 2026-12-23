# Web Search

`web-search` · latest **1.0.0** · runs as `lambda`

> Searches the web with AgentCore Web Search and returns citations per query (URL, title, date, domain), optionally with a model's answer. Never stores result text.

Searches the web with Amazon Bedrock AgentCore Web Search and returns, for each query, the citations: rank, URL, title, published date and domain. Use it to look things up during a pipeline: check a name, find the source of a claim, gather links for a summary or enrich a list of entities.

### Queries

- **Query**: one fixed query.
- **Queries Path**: a path in the input to a string or a list of strings.
- **Query Template** with **Items Path**: one query per item, filled from the item's fields, for example `{name} {affiliation}`. An item with nothing to fill gets no query and a `null` result. In Map Items the template runs over each chunk item.

Queries are cut to 200 characters. The same query twice (ignoring case and spacing) is searched once and both positions share the result.

### Options

| Option | Effect |
|---|---|
| Max Results | Results per query, 1 to 25 (default 5) |
| Only These Domains / Exclude Domains | Up to 100 domains each, for example `reuters.com` |
| Published After / Before | An ISO date or date-time, or a reference to an earlier step's date |
| Search Concurrency | Searches at once, 1 to 10 (default 2). Web Search allows 10 requests per second per account and Region, shared by every pipeline |
| Time Budget | Queries not reached in time come back with `error: time_budget` |
| Answer | A model reads each query's results and the node returns its `answer` with the citations |

### The answer prompt

With **Answer** on, the prompt receives two slots: `{{query}}` and `{{results}}`, a JSON list of `{n, title, url, publishedAt, text}` with each text cut to 600 characters. `answer` is the model's structured object when the prompt has an output contract, otherwise its text. A failed answer sets `error: answer_error` on that query and keeps its citations.

### What is stored

Result text is used in memory only. The output carries citations, never text, and the step's recorded calls (`calls.json`) keep each search with its result text replaced by its length. If Bedrock model-invocation logging is on in the account, the text sent to the answer model is logged there.

### Failures

- A permissions or setup fault (`AccessDeniedException`, `ResourceNotFoundException`, an SDK without the operation) stops searching for the rest of the step. The step still succeeds, with `web_search.status` `degraded` and the reason, so a pipeline can carry on without web results.
- A throttle or a failed search affects only that query (`error: throttled` or `search_error`), and the status is `partial`.
- Settings that cannot work (no query source, a bad domain, a date window that ends before it starts) fail the step.

### Permissions

The pipeline role gets `bedrock-agentcore:InvokeWebSearch` on the AWS-managed `tool/web-search.v1`, only when the pipeline contains this node. AgentCore Web Search must be available in the deployment's Region.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The step output holding the queries or the items Query Template runs over. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | results: one entry per query source, in order (null where a source had no query): {query, status, results[{rank, url, title, publishedAt, domain}], answer?, error?}. web_search: the run report. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `query` | Query | `text` | config | `` |  | One static query. Ignored when Queries Path or Query Template is set. |
| `queriesPath` | Queries Path | `text` | config | `` |  | Dot-path in the input to a query string or a list of query strings. |
| `queryTemplate` | Query Template | `text` | config | `` |  | One query per item, with {field} placeholders read from the item, for example {name} {affiliation}. An item whose placeholders are all empty gets no query. |
| `itemsPath` | Items Path | `text` | config | `` |  | Dot-path in the input to the list Query Template runs over. Empty for the input itself. In Map Items the chunk's items are used. |
| `maxResults` | Max Results | `number (integer)` | config | `5` |  | Results per query (1-25). |
| `includeDomains` | Only These Domains | `array` | config |  |  | Search only these domains (up to 100), for example reuters.com. |
| `excludeDomains` | Exclude Domains | `array` | config |  |  | Never return results from these domains (up to 100). |
| `publishedAfter` | Published After | `text` | config | `` |  | Only results published on or after this ISO date or date-time. A reference to an earlier step's date works too. |
| `publishedBefore` | Published Before | `text` | config | `` |  | Only results published on or before this ISO date or date-time. |
| `searchConcurrency` | Search Concurrency | `number (integer)` | config | `2` |  | Searches run at once (1-10). Web Search allows 10 requests per second per account and Region, shared by every pipeline. |
| `timeBudgetSeconds` | Time Budget (seconds) | `number` | config | `120` |  | Queries not reached in this time come back with error time_budget. |
| `answer` | Answer | `boolean` | config | `false` |  | Send each query's results to a model and return its answer with the citations. The prompt gets {{query}} and {{results}} (JSON: n, title, url, publishedAt, text). |
| `model` | Answer Model | `model_reference` | config |  |  | Model that answers from the results. |
| `prompt` | Answer Prompt | `prompt_reference` | config |  |  | Prompt with query and results variables. The answer is the model's object or text. |
| `maxTokens` | Max Tokens | `number (integer)` | config | `2000` |  | Most tokens per answer. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `none` |  | How much the model may think before it answers. None sends no reasoning setting. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Searches the web with AgentCore Web Search and returns citations per query |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
