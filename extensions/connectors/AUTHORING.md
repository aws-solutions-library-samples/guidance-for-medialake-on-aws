# Authoring a connector version

Read [`extensions/README.md`](../README.md) first.

## Files

```
extensions/connectors/<id>/          # e.g. s3 (template.yaml declares name: s3-connector)
  README.md
  <version>/
    template.yaml                    # capabilities and default configuration
    release.yaml
    src/, build.sh, tests/
```

`template.yaml`'s `version` must equal the directory name (G5). Its header comment
must not restate the version — that was the duplicate declaration that drifted in
two of eight files.

## `release.yaml` is the release date

The connector build (`infra/constructs/domain/connector_build_project.py`) reads
`release.yaml` from the version directory and writes `release_date`, `release_notes`,
`change_kind` and `breaking` onto the version catalog entry. `build_date` is kept
separately as governance. The build fails without a `release.yaml`.

The ad-hoc publish route (`POST /connectors/versions`) requires `releasedAt` for the
same reason: an ad-hoc publish is still a release, not a build instant.

## Walkthrough

Same shape as every family: copy the previous version dir, bump `version` in
`template.yaml`, write `release.yaml`, update `README.md` if what-it-is changed,
`make lint-extensions STRICT=1`, then the connector's own suite
(`scripts/ci/connector-suites.sh`).
