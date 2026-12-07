# Story

An editorial story or package that assets belong to — the whole-entity counterpart of the editorial.stories segment lane.

From 2.0.0 a story is also what the live pipeline (`live-hour-interviews-incremental` 1.6.0)
groups a live source's interviews and monologues into: one subject followed across parts and
hours. Its parts link to it with Part Of Story, its key people, organizations, topics and
locations with Has Key Entity, and each hour asset with Contains Story. The pipeline writes the
whole `entity.story` block (`summary`, `analysisStatus` live/final, `startAt`/`endAt`,
`hourAssetIds`, `sourceAssetIds`, `partCount`, `keyEntityIds`) on every change.
