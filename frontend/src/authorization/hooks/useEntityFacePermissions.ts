/**
 * `useEntityFacePermissions` — may this user read an identity's stored faces?
 *
 * The server is the authority: `GET /entities/{id}/faces` is gated at the edge by
 * `entities.faces:read`, a capability the built-in Viewer role does not hold (stored face
 * templates are biometric data, and an Activity feed filters `face.*` rows by the same
 * rule). This hook is the affordance mirror, so a surface that would only be refused
 * does not ask: a reader without the grant makes NO faces request, so there is no 403 in
 * the console and no empty or broken faces control. It never grants access.
 *
 * Face READS that the edge gates on plain `entities:read` (appearances, labels, the
 * collection settings) are deliberately not covered here: a Viewer may make those.
 */

import { useMemo } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility } from '../types';

export interface UseEntityFacePermissionsReturn {
  /** May list an identity's stored face templates (`entities.faces:read`). */
  canRead: boolean;
}

export function useEntityFacePermissions(): UseEntityFacePermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;
  return useMemo(() => ({ canRead: ability.can(Actions.READ, Subjects.ENTITY_FACE) }), [ability]);
}
