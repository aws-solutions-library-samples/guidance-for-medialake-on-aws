- **schema:** Breaking: a field's job on a screen now lives on its display entry. Each entry of
  `presentation.fieldDisplay` takes a `job`: `title`, `subtitle`, `thumbnail`, `geo`, `confidence`,
  `color_key`, `prose`, `progress`, `row_kind`, `part_number` or `part_ranges`. A block gives a
  field at most one job and holds each job on one field. The six block settings they replace
  (`titleField`, `subtitleField`, `thumbnailField`, `geoField`, `colorBy`, `confidenceField`) are
  removed with no migration, and a request that sends one is `422`. `PATCH /schemas/blocks/{blockId}`
  saves jobs at once with no draft or publish. A job on a scope that does not use it is `422`
  `SCHEMA-026`, a job held twice is `SCHEMA-082`, and a job on a field type it does not accept is
  `SCHEMA-083`. A block read returns each job inside `field_display`; `GET /entities/types` still
  returns `titleField`, `subtitleField`, `thumbnailField` and `geoField`, now computed from the jobs.
- **schema:** A number field's `unit` is one of `bytes`, `bps`, `kbps`, `Hz`, `fps`, `seconds`, `ms`,
  `px`, `LUFS` or `plain`, and only a `number` or `integer` field holds one (`422` `SCHEMA-084`).
  `GET /entities/types` returns `presentation.fieldFormats`, each field's type and unit, so a card
  can format a value by its field instead of its name. A field also takes `displayNames`, its
  display name per language, and the shipped fields carry French names.
- **schema:** Shipped blocks and schema templates move to jobs. The live interview lane names
  `status`, `kind`, `part` and `parts` and holds the progress, row kind and part jobs on them, the
  interview, story and scene lanes hold `prose` on `summary`, and `transcriptDurationSeconds` and
  `releaseYear` have units. An environment that already has a block keeps its settings.
- **schema:** An `enum` field takes `valueNames`, the display name of each value per language
  (`{"human_confirmed": {"en": "Confirmed", "fr": "Confirmé"}}`). A key must be a value of the field's
  enum, and the language and length rules are those of `displayNames`. The field routes, the version
  snapshot and `GET /entities/types` (`presentation.fieldFormats`) return it. The identity kind,
  verification, lifecycle and analysis status fields ship English and French names.
- **assets:** Each representation in `GET /assets/{assetId}` carries `technicalFormats`, the declared
  type and unit of the numeric keys in its `technical` map (sizes, durations, bit rates and counts),
  so a screen formats them by unit.
