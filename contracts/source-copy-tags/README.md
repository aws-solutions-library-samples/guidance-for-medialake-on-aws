# Source copy tags contract

The S3 object tags a connector writes on **each copy** it makes of a file that lives in
another system (a file-sharing service, a drive) into a bucket an S3 connector watches.
The S3 connector's worker already forwards an object's tags at registration
(`POST /assets`, `objectTags`); the Assets service reads these five to record where the
asset came from (`source_facts`, see `openwiki/domains/assets/ingest.md`). No source
system is named in the contract: the system is a tag **value**, so a later Dropbox or
Drive connector reuses it unchanged.

| Tag key | Value | Required |
|---|---|---|
| `medialake-copy-source-system` | `^[a-z][a-z0-9-]{0,31}$`, the connector type's name (`box`) | yes |
| `medialake-copy-connector-id` | the copying connector's id | yes |
| `medialake-copy-file-id` | the source system's file id | yes |
| `medialake-copy-version-id` | the source system's version id of the copied bytes | yes |
| `medialake-copy-checksum` | `{algorithm}:{value}` the source reported: `sha1:` + 40 lower-case hex, `md5:` + 32 lower-case hex, or `crc32c:` + the 8 lower-case hex characters of the big-endian value. A value that does not fit its algorithm is dropped by the reader | no |

## S3 limits and collisions

- S3 allows 10 tags per object, 128-character keys, 256-character values and the
  characters letters, digits, space and `+ - = . _ : / @`. The values above use a
  subset of those characters (no space). The contract takes 5 of the 10 tags.
- Tags other writers use on the same bucket: `medialake-tier` (tiering),
  `medialake-uploaded-by`, `medialake-upload-session`, `medialake-representation-purpose`,
  `medialake-group-key`, `medialake-asset-id`, `medialake-derived-from`,
  `medialake-source-asset`, `medialake-derivation` and the `medialake-model-*` tags. The
  `medialake-copy-` prefix is used by none of them. The S3 connector's
  `medialake.version-of` is an object annotation, not a tag.
- Long or free-text facts (path, owner, description) do not fit a tag. They go to the
  asset through `PUT /assets/{assetId}/source-facts`.
- All five tags are written together, so a reader never sees a half set. When the
  required four are not all present and valid, the Assets service records nothing from
  the tags.

## Code

`layers/shared-utilities/python/shared_utilities/source_copy_tags.py` holds the tag-name
constants, `build_source_copy_tags` (writer) and `parse_source_copy_tags` (reader). The
writer (a connector's copy engine) and the reader (the Assets service) import the same
module, and `layers/shared-utilities/tests/test_source_copy_tags.py` pins the module to
this schema and its fixtures.

## Fixtures

`source-copy-tags.valid.json` (all five, plus an unrelated tag that must be ignored),
`source-copy-tags.minimal.valid.json` (no SHA-1), `source-copy-tags.invalid.json` (a bad
system token, no version id and a malformed SHA-1).

Changing a required key needs the writer and the Assets service changed together and
`contracts/consumers.json` updated.
