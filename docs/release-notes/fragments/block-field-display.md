- **schema:** A block's display settings carry one ordered list, `presentation.fieldDisplay`, that
  says how a detail card draws each field. Each entry has a `name` and a state: `card` (a row on the
  card), `more` (behind the `＋ N more fields` pill) or `hidden` (not drawn on a detail card at all).
  The list order is the draw order, and a field the list does not name shows as a row after the
  listed ones. A new `presentation.unnamedKeys` setting (`more` or `hidden`) says what a card does
  with a value the block does not name. These settings are display only: a hidden field is still
  returned, searched, filtered, exported and editable, and version history still shows it.
  `PATCH /schemas/blocks/{blockId}` saves them at once with no draft or publish, and a name that is
  not a field of the block is `422` `SCHEMA-081`. Publishing a version removes the entries it no
  longer carries. A block read returns them as `field_display` and `unnamed_keys`;
  `GET /entities/types` returns `presentation.fieldDisplay` and `presentation.unnamedKeys`.
- **schema:** Shipped blocks and schemas set their field order and states. Machine identifiers such
  as person, speaker and face ids ship hidden, plumbing such as versions, producers and routing
  detail ships under the pill, and the lane blocks give their title and confidence fields a job (see the field jobs note). An
  environment that already has a block keeps its settings.
- **schema:** Breaking: `presentation.collapsedFields` and `presentation.fieldOrder` are removed, with no
  migration. Use `presentation.fieldDisplay`.
