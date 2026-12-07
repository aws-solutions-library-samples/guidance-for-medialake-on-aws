# Dedupe Items

`dedupe-items` · latest **1.0.0** · runs as `lambda`

> Keeps one entry per identity in a list: matches items on the first key field with a value, merges their fields by rule and maps every input item to its entry.

Keeps one entry per identity in a list. Use it before a step that works on each distinct thing once: before Map Items creates entities (so two iterations never create the same entity), before a search that should run once per name, or to collapse the same tag reported by several models.

### How items match

- **Key Fields** are tried in order, and the first one with a value is the item's key. An item keyed on `externalId` only matches other items keyed on `externalId`. It never matches an item keyed on `name`, because an id and a spelling are different evidence.
- **Normalise** decides when two values are the same. *Basic* ignores case, spacing and edge punctuation (`" Politics. "` and `politics` match). *Names* also drops leading titles and trailing legal suffixes (`Sen. Ty Sutton` and `Ty Sutton`, `Acme Inc.` and `ACME`). Accents and inner punctuation still count, so `Müller` and `Muller` stay two entries. This is the same normalisation the entity nodes use for identity keys.
- **Group By** keeps groups apart: with `entityTypeId`, the topic *Apple* and the company *Apple* are two entries.
- An item with no value in any key field is kept as its own entry and counted in `counts.unkeyed`.

### Output

- `items`: one entry per identity, in the order each was first seen. An entry is the first duplicate, with **Merge Rules** applied (for example `{"aliases": "union", "confidence": "max"}`) and, with **Keep Sources** on, the input positions it came from in `_sources`.
- `index`: for each input item, the position of its entry in `items`. Use it to map a per-entry result (an entity id) back to every original item.
- `counts`: `input`, `output`, `duplicates` and `unkeyed`.

### Limits

- At most 50,000 items. Split a bigger list with Map Items first.
- It does no fuzzy matching: "G. Pryce" and "Gareth Pryce" stay two entries. Fuzzy matching against existing entities is Find Match Entity's scored mode.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The step output holding the list at Items Path. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | items: one entry per identity, in first-seen order. index: for each input item, the position of its entry in items. counts: input, output, duplicates and unkeyed. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `itemsPath` | Items Path | `text` | config | `items` |  | Dot-path in the input to the list to deduplicate. Empty when the input itself is the list. |
| `keys` | Key Fields | `array` | config |  |  | Field paths compared in order; the first with a value is an item's key. An item keyed on one field never matches one keyed on another (an id is not a spelling). |
| `normalise` | Normalise | `select` | config | `basic` |  | How key values are compared. Basic ignores case, spacing and edge punctuation. Names also drops leading titles (Sen., Dr.) and trailing legal suffixes (Inc., Ltd). |
| `groupBy` | Group By | `text` | config | `` |  | Optional field that scopes keys, so items in different groups never merge (for example the entity type: a topic Apple and a company Apple stay apart). |
| `merge` | Merge Rules | `json` | config | `{}` |  | How a field is combined across duplicates, as {field: rule}: first, last, longest, union (lists), max or min. Fields not listed keep the first item's value. |
| `keepSources` | Keep Sources | `boolean` | config | `true` |  | Write the input positions each entry came from on the entry (in the Sources Field). |
| `sourcesField` | Sources Field | `text` | config | `_sources` |  | Field written on each entry with its input positions when Keep Sources is on. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Keeps one entry per identity in a list: matches items on the first key field |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
