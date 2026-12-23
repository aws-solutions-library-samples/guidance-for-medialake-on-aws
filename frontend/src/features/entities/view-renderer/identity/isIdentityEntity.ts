/**
 * Does this entity carry the persona-identity governance record (stored faces, voice,
 * evidence bindings)?
 *
 * ONE answer for every place that needs it: the Identity tab of the Provenance & activity
 * panel, the compact entry control on the page, and the remembered-tab fallback. Three
 * copies of this test would be three places to disagree about whether a person's stored
 * faces are reachable.
 *
 * The gate is `person`, or any entity that IS an identity (`identityKind` is set on it).
 * The type catalog cannot say whether a type is an identity type, but the entity can say
 * whether it is one, and that is the question the panels answer. The type is the entity's
 * OWN, from whichever of the two id-only reads has answered; on a type-unknown first paint
 * the answer is `false`, and callers re-render once the type resolves.
 */

import type { ContextSummary } from '../../api';
import type { Entity } from '../../types';

export function isIdentityEntity(
  entity: Pick<Entity, 'entityTypeId' | 'identityKind'> | undefined,
  summary?: Pick<ContextSummary, 'entityType'>
): boolean {
  const entityType = entity?.entityTypeId || summary?.entityType;
  return entityType === 'person' || entity?.identityKind !== undefined;
}
