/**
 * Workflow Restriction Rules
 *
 * Defines instance-level restrictions for Workflow resources based on workflow status.
 * Grant logic is handled by definePermissionSetRules (permission-set-driven).
 */

import type { AbilityBuilder } from '@casl/ability';
import { Actions, Subjects, WorkflowStatus } from '../constants';
import type { MediaLakeUser, AppAbility } from '../types';

/**
 * Defines workflow restriction rules (cannot-only).
 *
 * These restrictions apply regardless of what permissions the user has
 * via permission sets — they enforce business invariants on workflow state.
 *
 * @param builder - The ability builder to define rules on
 * @param user - The user to define rules for
 */
export function defineWorkflowRestrictions(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  const { cannot } = builder;
  const { tenantId } = user;

  // Archived workflows cannot be executed
  cannot(Actions.EXECUTE, Subjects.WORKFLOW, {
    tenantId,
    status: WorkflowStatus.ARCHIVED,
  });

  // Draft workflows cannot be executed
  cannot(Actions.EXECUTE, Subjects.WORKFLOW, {
    tenantId,
    status: WorkflowStatus.DRAFT,
  });

  // Active workflows cannot be deleted
  cannot(Actions.DELETE, Subjects.WORKFLOW, {
    tenantId,
    status: WorkflowStatus.ACTIVE,
  });
}
