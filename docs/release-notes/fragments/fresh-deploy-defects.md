- **schema:** On a fresh deploy the shipped entity and relationship types now carry their field
  summary, so `GET /entities/types` returns `presentation.fieldFormats` (each field's type,
  unit and enum value names) for them, and entity cards format their values by type and unit.
  Before, the catalog seeder announced shipped types without the summary that a normal publish
  sends, and every shipped type read as having no known fields.
- **pipelines:** The routed lower-third interview pipeline writes each interview row from the
  step that builds the rows, so rows carry `headline` and `participants`. Before, the lane
  writer had a second upstream and took its rows from it, and the rows held only `label`.
  Redeploy the installed pipeline to pick this up. A lane writer whose rows could come from
  two upstream steps is now refused when the pipeline is saved (`PIPE_052`): mark one edge
  primary or remove the other.
