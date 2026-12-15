# Character Entity View

The default page for a **character** — a role in a story (MovieLabs OMC *Character*), as
distinct from the `person` who plays it. A character is never an identity: it has no face,
voice or identity state, and the identity routes refuse it. Its real-world presence is the
people and assets that portray it, recorded as `depicts` edges
(`person → character` or `asset → character`, OMC *Depiction* with
`depictionType: portrayal`), each carrying the on-screen credit (`creditedAs`) and an
optional period.

| Section | Component | Bound to |
|---|---|---|
| `about` | `field-group` (rail) | `scriptName`, `species`, `aliases`, `description` |
| `where` | `map` (rail, `size: compact`) | outgoing `based-in` — a pin per real place |
| `graph` | `graph-launcher` (rail) | — |
| `portrayed-by` | `relationship-list` / `cards` | incoming `depicts`, `counterpartTypes: [person]`, edge fields `creditedAs`, `startDate`, `endDate` |
| `based-in` | `relationship-list` / `map-linked-cards` | outgoing `based-in`, edge fields `locationRole`, `note` |
| `assets` | `asset-gallery` | every asset linked to the character, including asset portrayals |

`based-in` pairs a character with a real `location` or a `narrative-location`. Only real
places carry a point, so a story place appears as a card without a pin. Every section is
an ordinary widget, so a tenant can rearrange or extend the page in the Entity View
Builder.

Design record: `openwiki/records/specs/narrative-location/`.
