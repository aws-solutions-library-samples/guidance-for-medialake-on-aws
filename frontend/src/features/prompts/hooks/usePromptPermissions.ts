/**
 * Prompt permission helpers.
 *
 * Maps the backend permission scopes (`prompts:read|create|update|delete|
 * publish|execute`) to booleans for conditional UI. Every action is a
 * first-class member of the CASL `Action` union, so no casts are needed —
 * `update` is the platform's canonical CRUD verb and the prompts service uses
 * it like every other domain.
 */

import { usePermission, Subjects } from '@/authorization';

export interface PromptPermissions {
  canRead: boolean;
  canCreate: boolean;
  canEdit: boolean;
  canDelete: boolean;
  canPublish: boolean;
  canExecute: boolean;
}

export function usePromptPermissions(): PromptPermissions {
  const { can } = usePermission();
  return {
    canRead: can('read', Subjects.PROMPT),
    canCreate: can('create', Subjects.PROMPT),
    canEdit: can('update', Subjects.PROMPT),
    canDelete: can('delete', Subjects.PROMPT),
    canPublish: can('publish', Subjects.PROMPT),
    canExecute: can('execute', Subjects.PROMPT),
  };
}
