---
name: asset-discovery
description: Find and inspect media assets in the Media Lake library by keyword, type, tags or metadata, and read one asset's details, tags or segments. Use when the user asks to find, search, list, look up or describe assets, clips, images, videos or audio. For questions that relate people, places, organisations or topics to each other or to media (who appears with whom, where, the moments about a topic, who is interviewed about it), use graph-search instead.
license: Apache-2.0
allowed-tools: medialake-api___search_assets medialake-api___get_asset medialake-api___list_asset_segments
---
# Asset discovery

1. Call `medialake-api___search_assets` with the user's words as `q` and `pageSize` 5. Add filters only for what the user named (type, tags, dates). For the request fields and filter syntax, read `references/search-filters.md`.
   To find an asset by its file name, search the whole name with its extension (`forest-road.jpg`). Titles are indexed so that a name without its extension (`forest-road`) or with spaces for hyphens can match nothing. If a name still finds nothing, search again with the filters only (no `q`) and `pageSize` 50, and pick the asset by its title. Do not give up after a few empty searches.
2. Summarize the results briefly. Name each asset by its title and asset ID so the user can open it.
3. For one asset's details, call `medialake-api___get_asset` (its description and tags are under `base`); for time-coded segments, `medialake-api___list_asset_segments`.

When the question is about entities together (two people in one asset, the places where they appear), or about the moments on a topic, person or organisation the library tracks (moments about interest rate policy, who is interviewed about chips), follow the graph-search skill instead of searching by keyword. A keyword search finds words in labels; the graph finds the interviews tagged with the topic.

Never invent an asset ID. If nothing matches, say so and suggest a broader search.
