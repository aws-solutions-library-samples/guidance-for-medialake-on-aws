# Narrative Location Entity View

The default page for a **narrative location** — a place in a story (MovieLabs OMC
*Narrative Location*), as distinct from a real `location`. Its real-world presence is
the set of places that stood in for it, recorded as `depicts` edges
(`location → narrative-location`, OMC *Depiction*), each carrying a `depictionScope`
(`exterior`, `interior`, `establishing`, `aerial`, `full`) and an optional period.

| Section | Component | Bound to |
|---|---|---|
| `where` | `map` (rail, `size: compact`) | incoming `depicts` — one pin per shooting location |
| `about` | `field-group` (rail) | `scriptName`, `aliases`, `description` |
| `graph` | `graph-launcher` (rail) | — |
| `shooting-locations` | `relationship-list` / `map-linked-cards` | incoming `depicts`, edge fields `depictionScope`, `startDate`, `endDate`, `note` |
| `depicted-over-time` | `timeline` | incoming `depicts` — a lane per shooting location, a bar per period |
| `assets` | `asset-gallery` | — |

Sections bound to the same relationship are linked: hovering a card raises its pin,
⌖ pans the map, and a timeline period dims what falls outside it. Every section is an
ordinary widget, so a tenant can rearrange or extend the page in the Entity View
Builder — for example, setting the map's size to `hero` and moving it to the content
area gives the map-dominant layout.

Design record: `openwiki/records/specs/narrative-location/`.
