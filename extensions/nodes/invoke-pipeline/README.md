# Invoke Pipeline

Invoke another managed pipeline as a child execution with full lineage propagation. Child carries SPAWNED lineage, failures propagate, aborts cascade.

## Children

- **One child, wait for it** (`single`, default). The wait is
  registered before the child is started, so a fast child cannot finish first.
- **One per item, don't wait** (`start_each`): one child per item of **Items** or
  **Items URI**; the step compiles to a plain Lambda Task (no task token) and continues
  as soon as every start is enqueued. The children's completions are not bridged back.
- **One per item, wait for all** (`wait_all`): one task token, one pending job per child
  and a `GROUP#` record (`register_async_job_group`). The completion router counts each
  child once and resumes the step once: success with every child listed, or failure at
  the first failed child (`failure_policy: fail_fast`; `wait_for_all` lists failures).
- Up to **Max Items** (default 100, at most 500). Each child's input is the Input Mapping
  over the step's input plus the item under **Item Field**; an item's `assetId` becomes
  the child's subject.
- Child execution names are derived from (execution, node, map item, redrive, retry,
  item index), so a duplicate invocation of the same attempt never starts a second child.
- `map_compatible: true`, `write_scope: item_isolated`: Invoke Pipeline can be the step
  of a Map Items node, where each item gets its own `single` child and its own wait.
  The collection modes are refused inside a Map.

