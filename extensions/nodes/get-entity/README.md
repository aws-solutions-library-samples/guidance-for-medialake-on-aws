# Get Entity

Reads entities (people, locations, series and the rest) by id and returns what the entity
service holds. Use it to bring an entity's name, type, metadata, links or key art into a
pipeline, for example before a prompt or a notification.

The node reads up to 100 ids in one `POST /entities/batch-get`. Leave **Entity IDs** empty to
read the run's entity subject, which is set when an entity started the run. With no ids and
no entity subject the step fails.

Each id is answered on its own:

- A readable entity is returned in `entities`. A **merged** entity is returned as its own row
  with `merged_into` set; the node does not follow it to the survivor. A **trashed** entity
  that the service still lets the pipeline read carries `trashed: true`.
- An id the service does not find, or will not show (for example a trashed entity), is listed
  in `missing` with its result, `not_found` or `no_access`.

**Include** adds one read per found entity: `metadata` (`GET /entities/{id}`),
`relationships` (`GET /entities/{id}/relationships`, up to 2000 links;
`relationships_complete` is false past that) and `key_art` (`GET /entities/{id}/key-art`).

The step goes out on **Entity** when at least one entity was read, and on **Not Found** when
none was. Turn on **Fail When Missing** to fail the step when any id is missing instead.

To read more than 100 ids, split them with Map Items.
