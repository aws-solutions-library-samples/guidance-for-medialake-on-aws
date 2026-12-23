# Person Entity View

Default Entity Page for Person: the Arrangement A reference composition and the `person`
archetype. A rail with the key art on the left (the portrait and the Bio), and three
section groups on the right:

- **Appearances**: "Appears in", where the person appears (`has-participant`), as one table for every
  kind of thing they can appear in (an interview, a story, an event, a scene, an asset). Its
  columns are the kind (shown only when the rows mix kinds), the start, the end and the
  length (an interview's position in its programme, or a story's or event's dates), then
  the person's `role` there and a `note`. Who made each link is not a column; add a
  "linked" column in the designer to show it. Below it, "Key stories": the stories the
  person is a key entity of (`has-key-entity`), with each story's start, end and length;
  stories reach people through that link, not through `has-participant`. Then the
  characters they portray (`depicts`).
- **Assets**: the assets the person is in.
- **Related entities**: locations, organizations (with the role of the affiliation) and
  where the person is mentioned, plus the Relationship graph launcher.

Every section binds data a person page can have. Version 1.1.0 dropped the unbound Profile
table, the Timeline (its only date, `birthDate`, is already in the header) and the Events cards (they
repeated the Appearances table).

Key stories, Portrays, Assets, Locations, Organizations and Mentioned in hide themselves when empty. Appears in and the Bio stay drawn, since an empty one is a prompt to add something, and the table's empty columns hide on their own.
