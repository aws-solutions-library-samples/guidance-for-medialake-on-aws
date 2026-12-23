- **schema:** A field of a block can have one job, which says what it is for on a screen: the
  title, subtitle, thumbnail or map point of a record, or on a segment lane the title, confidence
  chip, colour key, paragraph, In progress chip, ad break row, and the part number and ranges of a
  "Part n of m" chip. Pick it with the new **Job** pick beside a field's display pick on the block
  screen. The pickers for the title, subtitle, thumbnail and confidence fields in the block's
  Display settings are removed.
- **schema:** A number field's unit is now a pick from a fixed list (bytes, bits per second,
  kilobits per second, hertz, frames per second, seconds, milliseconds, pixels, LUFS, plain
  number) instead of free text, and a field can carry its display name in other languages.
- **frontend:** Screens format a value from its field's type and unit, not from its name: a bytes
  field reads as a size and a bits-per-second field as a bit rate whatever it is called, and a
  text field is always shown as written. A value with no field is shown by its runtime type only.
  Field labels on segment rows, the marker editor and cards come from the catalog in the user's
  language. Breaking: a relationship attribute with no typed field is drawn as stored, so a
  string of two years such as 2024-2025 is no longer drawn as a date range.
