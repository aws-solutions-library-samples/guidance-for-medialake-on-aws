/**
 * `useSchemaPermissions` — the client read of the `schemas` subject for the authoring screens.
 *
 * An affordance mirror, never a decision: every schema route is gated at the edge authorizer
 * and again in the handler. The roles the screens follow:
 *
 * * **Viewer** (`schemas:read`) reads.
 * * **Editor** also creates, edits, publishes, deprecates and archives (`schemas:create`,
 *   `update`, `publish`, `deprecate`, `archive`).
 * * **Admin** (`*:*`) also deletes never-published records (`schemas:delete`) and changes a
 *   block's write mode and versioning (`schemas:admin`, checked in the config handler).
 * * **Platform admin** (`platform.*:*`) edits system records. A tenant principal, even a
 *   tenant super-admin, never does (`SCHEMA-007`), which is why `canEdit` takes the record's
 *   origin.
 */

import { useMemo } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility } from '../types';

export interface UseSchemaPermissionsReturn {
  canRead: boolean;
  canCreate: boolean;
  canUpdate: boolean;
  canPublish: boolean;
  canDeprecate: boolean;
  canArchive: boolean;
  /** Delete a block or field that was never published. */
  canDelete: boolean;
  /** Change a block's write mode or versioning. */
  canAdmin: boolean;
  /** Holds platform authority, so may edit system (seeded) records. */
  isPlatformAdmin: boolean;
  /** Whether the caller may change a record of this origin at all. */
  mayChangeOrigin: (origin: string | undefined) => boolean;
}

export function useSchemaPermissions(): UseSchemaPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  return useMemo(() => {
    const isPlatformAdmin = ability.can(Actions.MANAGE, Subjects.PLATFORM);
    return {
      canRead: ability.can(Actions.READ, Subjects.SCHEMA),
      canCreate: ability.can(Actions.CREATE, Subjects.SCHEMA),
      canUpdate: ability.can(Actions.UPDATE, Subjects.SCHEMA),
      canPublish: ability.can(Actions.PUBLISH, Subjects.SCHEMA),
      canDeprecate: ability.can(Actions.DEPRECATE, Subjects.SCHEMA),
      canArchive: ability.can(Actions.ARCHIVE, Subjects.SCHEMA),
      canDelete: ability.can(Actions.DELETE, Subjects.SCHEMA),
      canAdmin: ability.can(Actions.ADMIN, Subjects.SCHEMA),
      isPlatformAdmin,
      mayChangeOrigin: (origin) => origin !== 'system' || isPlatformAdmin,
    };
  }, [ability]);
}
