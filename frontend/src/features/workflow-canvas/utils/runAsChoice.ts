/**
 * Which "Run as" choice a pipeline's stored run-as is, for PipelineRunAsControl.
 *
 * Kept apart from the component so the choice ids have one home and the rule is
 * testable on its own: a stored user is "Me" only when it is the signed-in
 * person, and any other stored user stays "another user" (shown, never offered).
 */

import type { PipelineRunAs } from '@/features/pipelines/types';

export const RUN_AS_ITSELF = '__ITSELF__';
export const RUN_AS_ME = '__ME__';
export const RUN_AS_TEAM = '__TEAM__';
export const RUN_AS_OTHER_USER = '__OTHER_USER__';

export function runAsChoice(
  runAs: PipelineRunAs | null | undefined,
  currentUserId: string | undefined
): string {
  if (!runAs) return RUN_AS_ITSELF;
  if (runAs.kind === 'team') return RUN_AS_TEAM;
  return runAs.id === currentUserId ? RUN_AS_ME : RUN_AS_OTHER_USER;
}
