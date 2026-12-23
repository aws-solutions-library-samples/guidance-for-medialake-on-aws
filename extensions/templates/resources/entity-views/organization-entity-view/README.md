# Organization Entity View

Default Entity Page for Organization. A stacked header (key art, name, type and country)
over two columns:

- **Featured in**: the interviews and stories that feature the organization
  (`features-organization`), as a table: the kind (shown only when the rows mix kinds), the
  start, the end and the length, then the organization's role there and a note.
- **Key stories**: the stories it is a key entity of (`has-key-entity`).
- **Mentioned in**: where it is mentioned (`mentions`).
- **People**: who is affiliated with it (`affiliated-with`), as cards.
- **Assets** and the **Relationship graph** launcher.

Every relationship section shows a short preview and pages the rest, so an organization
with hundreds of links stays one screen tall. The page has no unbound metadata table: an
organization type carries no governed namespace by default, and an unbound table renders
an authoring notice to every reader.
From 1.2.0 every section except the header and the graph launcher hides itself when the organization has nothing there. The news packages that create organizations (`live-source-interviews`, `news-interview-extraction-suite`, `news-persona-package` and the two diarization suites) install the relationship types it binds.
