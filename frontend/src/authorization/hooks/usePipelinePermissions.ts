/**
 * Pipeline Permission Hook
 *
 * React hook for checking pipeline-specific permissions.
 * Maps the backend pipeline permissions to boolean flags.
 */

import { Actions, Subjects } from '../constants';
import { usePermission } from './usePermission';

export interface UsePipelinePermissionsReturn {
  canRead: boolean;
  /**
   * Read raw execution log content. Deliberately separate from `canRead`: a
   * Viewer sees a step's status, timing and error class but not its log lines,
   * which may disclose payload detail. Gate the "View logs" affordance on this
   * so a caller who cannot read logs never sees a button that always fails.
   */
  canReadLogs: boolean;
  canCreate: boolean;
  canUpdate: boolean;
  canDelete: boolean;
  canExecute: boolean;
  canManageAliases: boolean;
  canViewCosts: boolean;
  canManageCircuits: boolean;
}

export function usePipelinePermissions(): UsePipelinePermissionsReturn {
  const { can } = usePermission();

  return {
    canRead: can(Actions.READ, Subjects.WORKFLOW),
    canReadLogs: can(Actions.READ_LOGS, Subjects.WORKFLOW),
    canCreate: can(Actions.CREATE, Subjects.WORKFLOW),
    canUpdate: can(Actions.UPDATE, Subjects.WORKFLOW),
    canDelete: can(Actions.DELETE, Subjects.WORKFLOW),
    canExecute: can(Actions.EXECUTE, Subjects.WORKFLOW),
    canManageAliases: can(Actions.MANAGE, Subjects.WORKFLOW),
    // `pipelines.costs:read` — its own subject, so this is NOT implied by being
    // able to read the run. The previous mapping asked for `workflows:export`,
    // a permission the backend does not issue, so this flag was always false and
    // the cost surface was unreachable for everyone including admins.
    canViewCosts: can(Actions.READ, Subjects.PIPELINE_COST),
    canManageCircuits: can(Actions.CONFIGURE, Subjects.WORKFLOW),
  };
}
