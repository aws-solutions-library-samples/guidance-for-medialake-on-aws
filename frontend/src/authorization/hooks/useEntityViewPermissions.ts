/**
 * `useEntityViewPermissions` — the ONE client read of the `entity-views` subject.
 *
 * The server is the authority: every `/entity-views` route is
 * gated twice, at the edge authorizer and again in the handler, and a refused
 * write answers `ENTITYVIEW-009`. This hook exists so the UI does not *offer*
 * what the server would refuse — it is an affordance mirror, never a decision.
 *
 * ## Why a hook rather than a `can()` at each call site
 *
 * `gatingGuardrail.test.ts` forbids a feature module from decoding
 * `custom:permissions` or building its own ability, and the per-domain hook is the
 * sanctioned shape (`useAssetPermissions`, `useCollectionPermissions`, …). Story
 * 3.3's builder route guard consumes `canAuthor` from here; nothing in
 * `features/entity-view-builder/` should reach for scopes directly.
 *
 * ## `canAuthor` is the route gate, and it is an OR
 *
 * The rule is *"a principal with no Entity View permissions has no route to any
 * authoring surface"* — so the gate is "holds ANY of the four", which mirrors the
 * server exactly twice over: the handler's `require_any_permission(*READ_PERMISSIONS)`
 * on the read routes, and the entity page's `summary.actions.manageViews`, which
 * the server computes as the same OR. Do not gate the route on `canCreate` alone:
 * an author who can only *update* an existing view would be locked out of the
 * surface that edits it.
 *
 * ## What this hook deliberately does NOT know
 *
 * The entity-view renderer and authoring surfaces are now the standard entity
 * experience — there is no tenant feature flag gating them. Reachability is
 * `permission` alone; `canAuthor` below is the authoring-surface route gate.
 */

import { useMemo } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility } from '../types';

export interface UseEntityViewPermissionsReturn {
  /** May create a draft view for a type (`entity-views:create`). */
  canCreate: boolean;
  /** May see the views management surface and open a definition. */
  canRead: boolean;
  /** May save a draft (`entity-views:update`). */
  canUpdate: boolean;
  /**
   * May publish / archive / roll back — the one authority that changes what
   * every consumer of a type sees. Withheld from the default power-user role.
   */
  canPublish: boolean;
  /** May discard a DRAFT (`entity-views:delete`); never a published version. */
  canDelete: boolean;
  /**
   * Holds ANY of the four — the authoring-surface route gate.
   */
  canAuthor: boolean;
}

export function useEntityViewPermissions(): UseEntityViewPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  return useMemo(() => {
    const canCreate = ability.can(Actions.CREATE, Subjects.ENTITY_VIEW);
    const canRead = ability.can(Actions.READ, Subjects.ENTITY_VIEW);
    const canUpdate = ability.can(Actions.UPDATE, Subjects.ENTITY_VIEW);
    const canPublish = ability.can(Actions.PUBLISH, Subjects.ENTITY_VIEW);
    const canDelete = ability.can(Actions.DELETE, Subjects.ENTITY_VIEW);

    return {
      canCreate,
      canRead,
      canUpdate,
      canPublish,
      canDelete,
      // Deliberately excludes `canRead`: the edge grants `entity-views:read` as a
      // capability the handler's any-of will not accept alone, so a read-only
      // grant is not currently an authoring principal on the server either.
      canAuthor: canCreate || canUpdate || canPublish || canDelete,
    };
  }, [ability]);
}
