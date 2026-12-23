# Topic Entity View

Default Entity Page for Topic. A stacked header (name, category and description) over
three relationship lists:

- **About this topic**: the interviews, stories and assets about the topic (`about-topic`).
- **Key stories**: the stories it is a key entity of (`has-key-entity`).
- **Mentioned in**: where it is mentioned (`mentions`).

Each list shows a short preview and pages the rest. A topic commonly has hundreds of
links, and the generic fallback page lists them all in one table.
From 1.2.0 Key stories and Mentioned in hide themselves when empty. The news packages that create topics install the relationship types it binds (including `has-key-entity`, which only the live package writes).
