/**
 * Schema Service authoring surfaces.
 *
 * The authoring order is Field → Block → major → Profile → Mount, and the pages follow it.
 * Mounts have no page: they are addressed under a profile and returned inline on its detail
 * read, so they live inside `ProfileDetailPage`.
 */

export { FieldsPage } from './FieldsPage';
export { BlocksPage } from './BlocksPage';
export { BlockDetailPage } from './BlockDetailPage';
export { ProfilesPage } from './ProfilesPage';
export { ProfileDetailPage } from './ProfileDetailPage';

// ── Cross-feature API surface ────────────────────────────────────────────────
// Exported because a block major is now the thing other features PIN. The prompts
// output-contract picker binds `{blockId, major}` where it used to bind a retired-model typed schema, so
// it needs the block catalog — and it should read it through this feature's hooks rather than
// re-deriving the query key, or a create in the Blocks page would not refresh the picker.
export { useSchemaBlocksInfinite, useSchemaBlock, schemaBlockKeys } from './api';
export type { SchemaBlock, BlockVersion } from './types';
