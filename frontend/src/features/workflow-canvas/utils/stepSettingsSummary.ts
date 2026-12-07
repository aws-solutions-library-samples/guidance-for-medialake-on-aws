/**
 * stepSettingsSummary — what a step changed from its defaults, for its canvas marker.
 *
 * Retries, the first wait, the multiplier, the time limit, compute, the join policy and
 * the on-failure choice each count when set; a note counts too, and its text follows.
 */

import type { NodeData } from '../types';
import {
  DEFAULT_JOIN_POLICY,
  DEFAULT_ON_FAILURE,
  JOIN_POLICY_KEY,
  ON_FAILURE_KEY,
} from './joinPolicy';

type T = (key: string, options?: Record<string, unknown>) => string;

export interface StepSettingsSummary {
  /** One short phrase per changed setting ("Timeout 300 s", "Retries 5"). */
  changes: string[];
  note: string | null;
}

function stored(data: Pick<NodeData, 'fieldValues'> & { configuration?: unknown }, key: string) {
  const values = {
    ...((data.configuration as Record<string, unknown> | undefined) ?? {}),
    ...(data.fieldValues ?? {}),
  };
  return values[key];
}

export function stepSettingsSummary(
  data: Pick<NodeData, 'fieldValues' | 'retryPolicy' | 'compute' | 'note'> & {
    configuration?: unknown;
  },
  t: T
): StepSettingsSummary {
  const changes: string[] = [];
  const add = (labelKey: string, value: string) =>
    changes.push(t('CANVAS.STEP_SETTING', { setting: t(labelKey), value }));
  const seconds = (count: number) => t('NODE_PANEL.SETTINGS.SECONDS', { count });

  if (typeof data.compute?.timeoutSeconds === 'number') {
    add('NODE_PANEL.SETTINGS.TIMEOUT', seconds(data.compute.timeoutSeconds));
  }
  if (data.compute?.profile) {
    add(
      'NODE_PANEL.SETTINGS.GROUP.COMPUTE',
      t(`NODE_PANEL.SETTINGS.PROFILE.${data.compute.profile}`)
    );
  } else if (typeof data.compute?.vcpu === 'number') {
    add(
      'NODE_PANEL.SETTINGS.GROUP.COMPUTE',
      t('NODE_PANEL.SETTINGS.COMPUTE_FARGATE_OPTION', {
        vcpu: data.compute.vcpu,
        memory: Math.round(((data.compute.memoryMb ?? 0) / 1024) * 10) / 10,
      })
    );
  }
  const retry = data.retryPolicy;
  if (typeof retry?.maxAttempts === 'number') {
    add('NODE_PANEL.SETTINGS.RETRIES', String(retry.maxAttempts));
  }
  if (typeof retry?.intervalSeconds === 'number') {
    add('NODE_PANEL.SETTINGS.FIRST_WAIT', seconds(retry.intervalSeconds));
  }
  if (typeof retry?.backoffRate === 'number') {
    add(
      'NODE_PANEL.SETTINGS.BACKOFF',
      t('NODE_PANEL.SETTINGS.TIMES', { value: retry.backoffRate })
    );
  }
  const join = stored(data, JOIN_POLICY_KEY);
  if (typeof join === 'string' && join !== DEFAULT_JOIN_POLICY) {
    add('NODE_PANEL.JOIN.LABEL', t(`NODE_PANEL.JOIN.${join.toUpperCase()}`));
  }
  const failure = stored(data, ON_FAILURE_KEY);
  if (typeof failure === 'string' && failure !== DEFAULT_ON_FAILURE) {
    add('NODE_PANEL.ON_FAILURE.LABEL', t(`NODE_PANEL.ON_FAILURE.${failure.toUpperCase()}`));
  }
  const note = typeof data.note === 'string' && data.note.trim() !== '' ? data.note : null;
  return { changes, note };
}
