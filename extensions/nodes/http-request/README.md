# HTTP Request

Calls an HTTPS API and returns its status, selected headers and body. Routes 2xx to Success, and 4xx or 5xx to Client Error or Server Error when Fail on Error is off.

## What is sent

The method, URL and query parameters you set, your headers, and for POST, PUT and
PATCH the body: JSON when Body is an object or list, text when it is a string. Every
field accepts `{{nodes.<alias>.output.<path>}}` references, including list indexes
and `?? default`.

POST, PUT, PATCH and DELETE also send an `Idempotency-Key` derived from the execution
and node, so a retried step sends the same key. A key you set in Headers wins.

## What comes back

`{outcome, status, ok, host, headers, body}`. `body` is parsed JSON when the response
says it is JSON (or Response Format is JSON), text otherwise, and `null` when empty.
`headers` holds only `content-type`, `content-length`, `etag`, `last-modified`,
`location`, `link`, `retry-after`, `x-request-id` and `x-ratelimit-*`; cookies are
never returned.

## Gotchas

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

## Pagination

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
