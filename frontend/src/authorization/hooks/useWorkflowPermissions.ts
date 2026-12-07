/**
 * useWorkflowPermissions Hook
 *
 * Domain-specific hook for Workflow permission checks.
 */

import { useMemo, useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility, WorkflowInstance, UseWorkflowPermissionsReturn } from '../types';

/**
 * Ensures a workflow object has __typename for CASL condition matching.
 */
function ensureTypename(workflow: Partial<WorkflowInstance> & { id: string }): WorkflowInstance {
  return {
    __typename: 'Workflow',
    ...workflow,
  } as WorkflowInstance;
}

/**
 * Hook for Workflow-specific permission checks.
 *
 * @returns Workflow permission flags and instance check functions
 *
 * @example
 * const { canExecute, canExecuteThis, canPause } = useWorkflowPermissions();
 *
 * if (canExecuteThis(workflow)) {
 *   // Show execute button
 * }
 */
export function useWorkflowPermissions(): UseWorkflowPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  // Type-based permission flags (memoized for stability)
  const typePermissions = useMemo(
    () => ({
      canRead: ability.can(Actions.READ, Subjects.WORKFLOW),
      canCreate: ability.can(Actions.CREATE, Subjects.WORKFLOW),
      canUpdate: ability.can(Actions.UPDATE, Subjects.WORKFLOW),
      canDelete: ability.can(Actions.DELETE, Subjects.WORKFLOW),
      canExecute: ability.can(Actions.EXECUTE, Subjects.WORKFLOW),
      canPause: ability.can(Actions.PAUSE, Subjects.WORKFLOW),
      canResume: ability.can(Actions.RESUME, Subjects.WORKFLOW),
      canClone: ability.can(Actions.CLONE, Subjects.WORKFLOW),
    }),
    [ability]
  );

  /**
   * Check if can update specific workflow instance.
   */
  const canUpdateThis = useCallback(
    (workflow: Partial<WorkflowInstance> & { id: string }): boolean => {
      const typedWorkflow = ensureTypename(workflow);
      return ability.can(Actions.UPDATE, typedWorkflow as unknown as typeof Subjects.WORKFLOW);
    },
    [ability]
  );

  /**
   * Check if can delete specific workflow instance.
   */
  const canDeleteThis = useCallback(
    (workflow: Partial<WorkflowInstance> & { id: string }): boolean => {
      const typedWorkflow = ensureTypename(workflow);
      return ability.can(Actions.DELETE, typedWorkflow as unknown as typeof Subjects.WORKFLOW);
    },
    [ability]
  );

  /**
   * Check if can execute specific workflow instance.
   */
  const canExecuteThis = useCallback(
    (workflow: Partial<WorkflowInstance> & { id: string }): boolean => {
      const typedWorkflow = ensureTypename(workflow);
      return ability.can(Actions.EXECUTE, typedWorkflow as unknown as typeof Subjects.WORKFLOW);
    },
    [ability]
  );

  /**
   * Check if can update specific field on workflows.
   */
  const canUpdateField = useCallback(
    (field: string): boolean => {
      return ability.can(Actions.UPDATE, Subjects.WORKFLOW, field);
    },
    [ability]
  );

  return {
    ...typePermissions,
    canUpdateThis,
    canDeleteThis,
    canExecuteThis,
    canUpdateField,
  };
}
