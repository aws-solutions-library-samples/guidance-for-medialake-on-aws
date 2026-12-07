# TMDB Lookup

Looks up a movie or TV show on The Movie Database (TMDB) by title/year and emits structured metadata (synopsis, genres, cast, artwork URLs) shaped for the update-asset-metadata node. Read-only: the node writes nothing itself.

The credential comes from a TMDB integration bound on the `integration` parameter — either the v4 API Read Access Token (sent as `Authorization: Bearer`) or the v3 API Key (sent as `api_key`), told apart by shape and sent to api.themoviedb.org only. The `match` and `no_match` outputs declare their fields in the manifest's `output_schema`.
