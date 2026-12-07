# HTTP Request

`http-request` · latest **1.0.0** · runs as `lambda`

> Calls an HTTPS API with an optional stored credential and returns its status, selected headers and body; a GET can follow pages. Routes 4xx or 5xx to Client or Server Error when Fail on Error is off.

Calls an HTTPS API and returns its status, selected headers and body. Routes 2xx to Success, and 4xx or 5xx to Client Error or Server Error when Fail on Error is off.

### What is sent

The method, URL and query parameters you set, your headers, and for POST, PUT and
PATCH the body: JSON when Body is an object or list, text when it is a string. Every
field accepts `{{nodes.<alias>.output.<path>}}` references, including list indexes
and `?? default`.

POST, PUT, PATCH and DELETE also send an `Idempotency-Key` derived from the execution
and node, so a retried step sends the same key. A key you set in Headers wins.

### What comes back

`{outcome, status, ok, host, headers, body}`. `body` is parsed JSON when the response
says it is JSON (or Response Format is JSON), text otherwise, and `null` when empty.
`headers` holds only `content-type`, `content-length`, `etag`, `last-modified`,
`location`, `link`, `retry-after`, `x-request-id` and `x-ratelimit-*`; cookies are
never returned.

### Gotchas

- Only public HTTPS addresses are reachable. Private, loopback, link-local (including
  the instance metadata address) and reserved ranges are refused, on every redirect.
- **Credentials.** Choose an integration in **Credential** and how it is sent:
  Bearer token, a header you name (with an optional prefix), a query parameter you name,
  or Basic auth (a username-and-password integration). Only integrations whose **node
  types** include HTTP Request are offered and accepted at deploy. If the integration
  lists **allowed hosts** (`api.example.com`, `*.example.com`), the credential goes only
  there; with none it goes to the host this step calls. Every page of a paged GET
  carries it; a redirect to another origin drops it. A stored secret anywhere else in
  the request, such as pasted into Headers, is refused.
- **OAuth 2.0 client credentials.** An integration with that auth method holds
  a client id, a client secret, a token URL and optional scopes and audience. Each run
  exchanges them at the token URL (HTTP Basic first; the form body if the server
  answers `invalid_client`) and sends the access token as a Bearer token or in a header
  you name; Query and Basic are refused for it. The secret goes only to the token URL's
  host, the token is reused until a minute before it expires, and a 401 or 403 from the
  API gets one retry with a new token. Neither appears in the output or the Calls tab.
- **An echoed credential is redacted.** When the API sends the credential back
  (httpbin's `/bearer`, a token-introspection endpoint, an error quoting the request),
  the body, returned headers and paged items carry a label in its place, because a node
  may not write a credential to S3.
- 429 is retried honouring `Retry-After`. 5xx is retried for GET only: a retried POST
  could do its work twice. After retries, a 5xx fails the step, or routes to Server
  Error when Fail on Error is off (with an empty body).
- A response over Max Response Size fails the step, whatever Fail on Error says.

### Pagination

For a GET, set **Pagination** to follow pages and combine their items:

| Mode | The server says there is more with | You set |
|---|---|---|
| Auto-detect | any of the below, read from the first response | nothing (Items Path if it guesses wrong) |
| Link header | `Link: <…>; rel="next"` | — |
| Next URL in the body | `{"links": {"next": "…"}}`, `next`, `@odata.nextLink` | Next URL path |
| Cursor in the body | `{"next_cursor": "…"}`, `nextToken`, Stripe's `has_more` | Cursor path and query parameter |
| Page number or offset | `?page=2`, `?offset=100` | Query parameter, counter, page size |

Auto names what it saw in `pagination.evidence`, so you can switch to the explicit mode
once you know. Every page must be on the first page's host, and goes through the same
address checks. Paging stops at the last page, **Max Pages** or **Max Items**, and
`stopped` says which; a page that answers anything but 2xx fails the step.

The combined list is always written to S3 (`items_uri`, `{items, count}`) and is also in
`items` when it is under 128 KB, where later steps reference it as
`{{nodes.<this step>.output.items}}`. A larger list is only in `items_uri`: pass
`{{nodes.<this step>.output.items_uri}}` as **Items URI** to List Operations or
Publish Event per Item.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data, available to URL, query, headers and body through {{...}} references. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `success` |  | The API answered 2xx. |
| `client_error` |  | The API answered 4xx and Fail on Error is off. |
| `server_error` |  | The API still answered 5xx after retries and Fail on Error is off. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `method` | Method | `select` | config | `GET` |  | The HTTP method. POST, PUT, PATCH and DELETE are not retried on 5xx, and carry an Idempotency-Key that stays the same when the step is retried. |
| `url` | URL | `text` | config |  |  | HTTPS URL to call. Supports {{...}} references. Private, loopback and link-local addresses are refused. |
| `query` | Query Parameters | `keyvalue` | config | `{}` |  | Added to the URL's query string, URL-encoded. |
| `auth` | Credential | `integration_reference` | config |  |  | Optional integration holding the API's key, token, username and password, or OAuth 2.0 client credentials (exchanged for an access token on each run). Only integrations classified for HTTP Request nodes are offered; if the integration lists allowed hosts, the credential is sent only to those. Never kept in node configuration. |
| `authPlacement` | Send Credential As | `select` | config | `bearer` |  | How the credential goes on each request (every page too). Basic needs a username-and-password integration. An OAuth 2.0 integration sends its access token as Bearer or in a header you name. |
| `authName` | Header or Parameter Name | `text` | config | `` |  | For a header (X-Api-Key) or a query parameter (api_key). |
| `authPrefix` | Header Value Prefix | `text` | config | `` |  | For a header: text before the credential, e.g. 'Token ' or 'Bearer '. |
| `headers` | Headers | `keyvalue` | config | `{}` |  | Request headers. Host, Content-Length and Accept-Encoding are set by the node. Put credentials in Credential, not here: a request carrying a stored secret anywhere else is refused. |
| `body` | Body | `json` | either | `{}` |  | Sent as JSON for POST, PUT and PATCH; a plain string is sent as text. Supports {{...}} references. |
| `responseType` | Response Format | `select` | config | `auto` |  | Auto parses JSON when the response says it is JSON and returns text otherwise. JSON fails the step when a 2xx body is not JSON. |
| `paginate` | Pagination | `select` | config | `none` |  | For a GET: follow pages and combine their items. Auto reads the first response and picks the style the server uses; choose one to say exactly how. Every page must be on the first page's host. |
| `itemsPath` | Items Path | `text` | config | `` |  | Where each page's list is in the body (data, results, hits.hits). Leave empty to detect it, or when the body is the list. |
| `pageNextPath` | Next URL / Cursor Path | `text` | config | `` |  | Next URL in the body, or Cursor: where the value is (links.next, next_cursor, meta.next_cursor). |
| `pageParam` | Page Query Parameter | `text` | config | `` |  | Cursor: the query parameter the cursor goes back as (cursor, pageToken). Page: the page-number or offset parameter (page, offset). |
| `pageCounter` | Page Counter | `select` | config | `number` |  | Page: count pages (1, 2, 3) or offsets (0, 100, 200). |
| `pageSize` | Page Size | `number (integer)` | config | `0` |  | Page: items per page. A shorter page ends paging, and an offset steps by it. |
| `maxPages` | Max Pages | `number (integer)` | config | `10` |  | Stop after this many pages (1–100). The output says stopped: max_pages. |
| `maxItems` | Max Items | `number (integer)` | config | `1000` |  | Stop after this many items (1–50000). The output says stopped: max_items. |
| `maxResponseKB` | Max Response Size (KB) | `number` | config | `256` |  | A larger response fails the step. 1–4096. |
| `failOnError` | Fail on Error | `boolean` | config | `true` |  | Fail the step on 4xx, and on 5xx after retries. When off, they route to the Client Error and Server Error outputs instead. 429 is always retried. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Calls an HTTPS API with an optional stored credential and returns its status, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
