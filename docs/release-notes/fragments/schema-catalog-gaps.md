- **schema:** Every closed list of values the catalog ships now has a display name for each value
  in English and French, so screens show "Named by a person" or "Nommé par une personne" rather
  than the stored value `human`. A test now fails when a shipped value has no name in a language
  the screens ship.
- **schema:** Interview rows declare `participants` as a field: a list with one entry per voice
  (speaker label, name, role, affiliation and the name card read for them). Before, the field
  was not declared and rows kept it as an undeclared extra key, which screens and search did
  not treat as part of the interview. The three interview comparison lanes declare it too.
  The interview row now shows each participant as name, role and affiliation
  (`Anna Wong · Chief U.S. Economist`). Re-import the interview schema to pick this up.
- **schema:** A catalog field that holds a list of objects can name the item keys a screen
  draws, in order (`itemLabel`, at most four keys). Fields read and write it like
  `valueNames`. Without it, object items are not drawn.
- **assets:** The share of transcript words with a measured recognition confidence
  (`confidence_coverage` on caption and transcript files) is now declared as a number, so the
  Files panel formats it instead of guessing from the value.
