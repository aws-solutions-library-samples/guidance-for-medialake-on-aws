/**
 * serverIssues — where the last pipeline save's problems show in the panel.
 *
 * An issue with a `field` goes on that box: a node parameter by its top-level name (a
 * group child's dotted path lands on its group), a step setting by its step key. An
 * issue without a field, or with one the panel has no box for, goes to the summary.
 * Each is worded through its code's `ERRORS.<code>` template, the English message as the
 * fallback. Editing the field drops its issues.
 */

import { getSaveIssuesActions, getSaveIssues, type SaveIssue } from '../../store/saveIssuesStore';
import { problemMessage } from '../../utils/saveFailure';
import {
  STEP_ALIAS_KEY,
  STEP_BACKOFF_KEY,
  STEP_LABEL_KEY,
  STEP_NOTE_KEY,
  STEP_RETRIES_KEY,
  STEP_TIMEOUT_KEY,
  STEP_WAIT_KEY,
  STEP_COMPUTE_KEY,
} from './validatePanel';

type T = (key: string, options?: Record<string, unknown>) => string;

/** A step setting's wire path → the panel's key for its box. */
const STEP_KEYS: Record<string, string> = {
  alias: STEP_ALIAS_KEY,
  label: STEP_LABEL_KEY,
  'compute.timeoutSeconds': STEP_TIMEOUT_KEY,
  compute: STEP_COMPUTE_KEY,
  'compute.profile': STEP_COMPUTE_KEY,
  'compute.vcpu': STEP_COMPUTE_KEY,
  'compute.memoryMb': STEP_COMPUTE_KEY,
  'retryPolicy.maxAttempts': STEP_RETRIES_KEY,
  'retryPolicy.intervalSeconds': STEP_WAIT_KEY,
  'retryPolicy.backoffRate': STEP_BACKOFF_KEY,
  note: STEP_NOTE_KEY,
};

export interface PlacedIssues {
  parameters: Record<string, string>;
  step: Record<string, string>;
  unplaced: string[];
}

export function placeServerIssues(
  issues: readonly SaveIssue[],
  parameterNames: ReadonlySet<string>,
  t: T
): PlacedIssues {
  const placed: PlacedIssues = { parameters: {}, step: {}, unplaced: [] };
  for (const issue of issues) {
    const message = problemMessage(issue, t);
    const top = issue.field?.split('.')[0];
    if (issue.fieldScope === 'step' && issue.field && STEP_KEYS[issue.field]) {
      placed.step[STEP_KEYS[issue.field]!] ??= message;
    } else if (issue.fieldScope !== 'step' && top && parameterNames.has(top)) {
      placed.parameters[top] ??= message;
    } else {
      placed.unplaced.push(message);
    }
  }
  return placed;
}

/** Drop a node's issues about `name` (or a child of it) once it is edited. */
export function clearServerIssue(instanceId: string, name: string): void {
  const issues = getSaveIssues()[instanceId];
  if (!issues) return;
  const actions = getSaveIssuesActions();
  for (const field of new Set(issues.map((i) => i.field))) {
    if (field && (field === name || field.startsWith(`${name}.`)))
      actions.clearField(instanceId, field);
  }
}

/** A panel step key (`timeoutSeconds`) → the wire path its issues name. */
export function stepWireField(key: string): string {
  return (
    {
      timeoutSeconds: 'compute.timeoutSeconds',
      maxAttempts: 'retryPolicy.maxAttempts',
      intervalSeconds: 'retryPolicy.intervalSeconds',
      backoffRate: 'retryPolicy.backoffRate',
    }[key] ?? key
  );
}
