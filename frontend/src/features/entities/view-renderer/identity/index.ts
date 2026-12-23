/**
 * Per-entity-type identity — the one module everything that identifies a type
 * goes through, so identity cannot drift between the header chip, the breadcrumb
 * crumbs and (later) relationship rows and graph nodes.
 */

export { EntityTypeChip } from './EntityTypeChip';
export {
  GRAPH_FOCUS_RADIUS,
  GRAPH_NEIGHBOUR_RADIUS,
  GRAPH_NEIGHBOUR_TINT_ALPHA,
  IDENTITY_TINT_ALPHA,
  identityGradientStyle,
  identityGraphNode,
  identitySurface,
} from './identityClasses';
export type { IdentityGraphNode, IdentitySurface } from './identityClasses';
export {
  DEFAULT_ENTITY_TYPE_ICON,
  humanizeSlug,
  resolveEntityIdentity,
  useEntityIdentity,
  useEntityIdentityResolver,
} from './useEntityIdentity';
export type { EntityIdentity } from './useEntityIdentity';
export { isIdentityEntity } from './isIdentityEntity';
