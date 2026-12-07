# Dedupe Items

Keeps one entry per identity in a list. Use it before a step that works on each distinct thing once: before Map Items creates entities (so two iterations never create the same entity), before a search that should run once per name, or to collapse the same tag reported by several models.

## How items match

- **Key Fields** are tried in order, and the first one with a value is the item's key. An item keyed on `externalId` only matches other items keyed on `externalId`. It never matches an item keyed on `name`, because an id and a spelling are different evidence.
- **Normalise** decides when two values are the same. *Basic* ignores case, spacing and edge punctuation (`" Politics. "` and `politics` match). *Names* also drops leading titles and trailing legal suffixes (`Sen. Ty Sutton` and `Ty Sutton`, `Acme Inc.` and `ACME`). Accents and inner punctuation still count, so `Müller` and `Muller` stay two entries. This is the same normalisation the entity nodes use for identity keys.
- **Group By** keeps groups apart: with `entityTypeId`, the topic *Apple* and the company *Apple* are two entries.
- An item with no value in any key field is kept as its own entry and counted in `counts.unkeyed`.

## Output

- `items`: one entry per identity, in the order each was first seen. An entry is the first duplicate, with **Merge Rules** applied (for example `{"aliases": "union", "confidence": "max"}`) and, with **Keep Sources** on, the input positions it came from in `_sources`.
- `index`: for each input item, the position of its entry in `items`. Use it to map a per-entry result (an entity id) back to every original item.
- `counts`: `input`, `output`, `duplicates` and `unkeyed`.

## Limits

- At most 50,000 items. Split a bigger list with Map Items first.
- It does no fuzzy matching: "G. Pryce" and "Gareth Pryce" stay two entries. Fuzzy matching against existing entities is Find Match Entity's scored mode.
