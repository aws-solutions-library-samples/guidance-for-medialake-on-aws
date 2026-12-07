# TMDB Lookup

`tmdb-lookup` · latest **1.0.0** · runs as `lambda`

> Looks up a movie or TV show on The Movie Database (TMDB) by title/year and emits structured metadata (synopsis, genres, cast, artwork URLs) shaped for the update-asset-metadata node.

Looks up a movie or TV show on The Movie Database (TMDB) by title/year and emits structured metadata (synopsis, genres, cast, artwork URLs) shaped for the update-asset-metadata node. Read-only: the node writes nothing itself.

The credential comes from a TMDB integration bound on the `integration` parameter — either the v4 API Read Access Token (sent as `Authorization: Bearer`) or the v3 API Key (sent as `api_key`), told apart by shape and sent to api.themoviedb.org only. The `match` and `no_match` outputs declare their fields in the manifest's `output_schema`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `asset` |  | Upstream payload carrying the title (and optionally year) to look up when the config fields are empty or use {{path}} references. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `match` |  | Structured TMDB metadata (title, overview, genres, cast, artwork URLs) shaped for the update-asset-metadata node. |
| `no_match` |  | Typed outcome emitted when TMDB returns no result for the query; echoes the query so downstream branches can react. |
| `failure` |  | Emitted when the lookup fails (credential, throttling, or TMDB API error). |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `integration` | TMDB API Key or Read Access Token | `integration_reference` | config |  |  | The tenant's TMDB integration holding either the v3 API Key or the v4 API Read Access Token (TMDB settings → API). Sent only to api.themoviedb.org — the token as a Bearer header, the key as the api_key parameter TMDB requires for it. Stored as an integration and read at run time; never kept in node configuration. |
| `title` | Title | `text` | config |  |  | Title to search on TMDB. Supports {{path.to.value}} interpolation against upstream data; when empty, falls back to the upstream payload's 'title' (or 'name') field. |
| `year` | Year | `text` | config |  |  | Optional release year (movie) or first-air-date year (tv) to narrow the search. |
| `media_type` | Media Type | `select` | config | `movie` |  | Whether to search TMDB's movie or TV catalog. |
| `language` | Language | `text` | config | `en-US` |  | BCP-47 language tag for localized metadata (e.g. en-US, fr-FR). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Looks up a movie or TV show on The Movie Database (TMDB) by title/year and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
