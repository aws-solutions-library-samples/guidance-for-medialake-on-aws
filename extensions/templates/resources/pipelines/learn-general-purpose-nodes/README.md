# Learn: General-Purpose Nodes

Calls a public JSON API and turns the answer into a small report, using the nodes that
work on plain data rather than on media.

## What it does

1. **Run it** (`manual-trigger`) — start it from the canvas.
2. **Fetch releases** (`http-request`, **Fail on Error** off) — `GET` the releases URL
   (default: the AWS CDK repository's five newest releases). The step routes on the
   answer: **success** (2xx) goes on, **client error** (4xx, such as a wrong repository
   name) goes to *Explain the error*, and a server error (5xx), which has nothing
   connected, ends the run successfully.
3. **Newest N** (`list-ops`, Limit) — keeps the first `release_count` releases from the
   response body, referenced as `{{nodes.fetch.output.body}}`.
4. Two steps read that list:
   - **Pick fields** (`transform`) — `items.{"name": name, "tag": tag_name, ...}`.
   - **Count downloads** (`transform`) — sums the files' download counts, and fails on
     purpose with `$error()` when no release has any files. Its **If this step fails** is
     **Run its failure output, then continue**, and its **Failure** output runs *Note the skip*, so a failure here does
     not fail the run. The step shows as failed with "Run continued".
5. **Build the report** (`transform`) — **Run this step when** is **Every input finished, even if
   some failed** (`all_done`), so it runs whether or not the count worked. It reads both inputs through
   `$inputs.<alias>` and falls back to `"not counted"` when the count has no output.

## Things to try

- Point `releases_url` at a repository with no release files (or a misspelt one) to see
  the failure path and the client-error route.
- Change *Newest N* to **Filter** or **Sort**, or add a condition on `prerelease`.
- Turn on pagination on *Fetch releases* (**Pagination: Auto-detect**) and pass
  `{{nodes.fetch.output.items_uri}}` to *Newest N* as **Items URI** for long lists.

## Gotchas

- GitHub allows about 60 unauthenticated requests an hour from one address. For more,
  add a GitHub token as an integration and choose it in the step's **Credential**.
- A tolerated failure leaves no output, so a step that reads it needs a fallback
  (`$exists(...)`, or `?? "default"` in a `{{nodes...}}` reference).
