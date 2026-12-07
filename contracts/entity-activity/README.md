# Entity Activity contracts

The read shapes of an entity's history:

| Schema | Served by |
|---|---|
| `activity.schema.json` | write responses; `GET /entities/{id}/activity` |
| `core-versions.schema.json` | `GET /entities/{id}/versions` |
| `core-version-diff.schema.json` | `GET /entities/{id}/versions/diff?from=&to=` |

Activity rows are written in the same DynamoDB transaction as the change they
describe and name related objects by id only. Core version routes never mix
metadata versions; namespace versions keep their own routes and the
`metadata-diff` contract.

Producers validate against these schemas in `backend/tests/entities`; the
fixtures are checked by `contracts/tests/test_entity_activity.py`.
