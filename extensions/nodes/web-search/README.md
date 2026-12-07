# Web Search

Searches the web with Amazon Bedrock AgentCore Web Search and returns, for each query, the citations: rank, URL, title, published date and domain. Use it to look things up during a pipeline: check a name, find the source of a claim, gather links for a summary or enrich a list of entities.

## Queries

- **Query**: one fixed query.
- **Queries Path**: a path in the input to a string or a list of strings.
- **Query Template** with **Items Path**: one query per item, filled from the item's fields, for example `{name} {affiliation}`. An item with nothing to fill gets no query and a `null` result. In Map Items the template runs over each chunk item.

Queries are cut to 200 characters. The same query twice (ignoring case and spacing) is searched once and both positions share the result.

## Options

| Option | Effect |
|---|---|
| Max Results | Results per query, 1 to 25 (default 5) |
| Only These Domains / Exclude Domains | Up to 100 domains each, for example `reuters.com` |
| Published After / Before | An ISO date or date-time, or a reference to an earlier step's date |
| Search Concurrency | Searches at once, 1 to 10 (default 2). Web Search allows 10 requests per second per account and Region, shared by every pipeline |
| Time Budget | Queries not reached in time come back with `error: time_budget` |
| Answer | A model reads each query's results and the node returns its `answer` with the citations |

## The answer prompt

With **Answer** on, the prompt receives two slots: `{{query}}` and `{{results}}`, a JSON list of `{n, title, url, publishedAt, text}` with each text cut to 600 characters. `answer` is the model's structured object when the prompt has an output contract, otherwise its text. A failed answer sets `error: answer_error` on that query and keeps its citations.

## What is stored

Result text is used in memory only. The output carries citations, never text, and the step's recorded calls (`calls.json`) keep each search with its result text replaced by its length. If Bedrock model-invocation logging is on in the account, the text sent to the answer model is logged there.

## Failures

- A permissions or setup fault (`AccessDeniedException`, `ResourceNotFoundException`, an SDK without the operation) stops searching for the rest of the step. The step still succeeds, with `web_search.status` `degraded` and the reason, so a pipeline can carry on without web results.
- A throttle or a failed search affects only that query (`error: throttled` or `search_error`), and the status is `partial`.
- Settings that cannot work (no query source, a bad domain, a date window that ends before it starts) fail the step.

## Permissions

The pipeline role gets `bedrock-agentcore:InvokeWebSearch` on the AWS-managed `tool/web-search.v1`, only when the pipeline contains this node. AgentCore Web Search must be available in the deployment's Region.
