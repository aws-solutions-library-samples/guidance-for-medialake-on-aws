/**
 * The State settings form ↔ `settings.state`.
 *
 * Pure: the dialog renders a `StateSettingsForm` and saves `toStateSettings(form)`.
 * The backend is the validator (`PIPE_049`); these helpers only shape the block and
 * offer the canvas's group-key suggestions.
 */

import {
  PIPELINE_STATE_SCOPES,
  type PipelineStateScopeName,
  type PipelineStateSettingsRequest,
} from './pipelineSettings';

/** Defaults the backend fills for a listed scope (`domain.state_settings.SCOPE_DEFAULTS`). */
export const STATE_SCOPE_DEFAULTS: Record<
  PipelineStateScopeName,
  { ttlDays: number; maxDocumentBytes: number }
> = {
  pipeline: { ttlDays: 30, maxDocumentBytes: 4 * 1024 * 1024 },
  step: { ttlDays: 30, maxDocumentBytes: 4 * 1024 * 1024 },
  execution: { ttlDays: 2, maxDocumentBytes: 1024 * 1024 },
};

export interface StateScopeForm {
  enabled: boolean;
  ttlDays: number;
  maxDocumentBytes: number;
}

export interface StateSettingsForm {
  enabled: boolean;
  /** The stored epoch; a reset raises it by one on save. */
  epoch: number;
  resetOnNextDeploy: boolean;
  partitions: number;
  groupKey: string;
  /** Kept as read: the form does not edit per-origin overrides, it carries them. */
  groupKeyByOrigin: Record<string, string | null>;
  singleFlight: boolean;
  scopes: Record<PipelineStateScopeName, StateScopeForm>;
}

function num(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

/** The form for a pipeline's stored `settings.state` (or a disabled default). */
export function toStateSettingsForm(
  state: PipelineStateSettingsRequest | null | undefined
): StateSettingsForm {
  const scopes = {} as Record<PipelineStateScopeName, StateScopeForm>;
  for (const scope of PIPELINE_STATE_SCOPES) {
    const stored = state?.scopes?.[scope];
    scopes[scope] = {
      enabled: !!state && stored !== undefined,
      ttlDays: num(stored?.ttlDays, STATE_SCOPE_DEFAULTS[scope].ttlDays),
      maxDocumentBytes: num(stored?.maxDocumentBytes, STATE_SCOPE_DEFAULTS[scope].maxDocumentBytes),
    };
  }
  return {
    enabled: !!state,
    epoch: num(state?.epoch, 1),
    resetOnNextDeploy: false,
    partitions: num(state?.partitions, 1),
    groupKey: state?.groupKey ?? '',
    groupKeyByOrigin: { ...(state?.groupKeyByOrigin ?? {}) },
    singleFlight: !!state?.singleFlight,
    scopes,
  };
}

/** The `settings.state` block the form describes; `null` turns state off. */
export function toStateSettings(form: StateSettingsForm): PipelineStateSettingsRequest | null {
  if (!form.enabled) return null;
  const scopes: PipelineStateSettingsRequest['scopes'] = {};
  for (const scope of PIPELINE_STATE_SCOPES) {
    const value = form.scopes[scope];
    if (value.enabled) {
      scopes[scope] = { ttlDays: value.ttlDays, maxDocumentBytes: value.maxDocumentBytes };
    }
  }
  const groupKey = form.groupKey.trim();
  return {
    epoch: form.resetOnNextDeploy ? form.epoch + 1 : form.epoch,
    partitions: form.partitions,
    groupKey: groupKey || null,
    ...(Object.keys(form.groupKeyByOrigin).length > 0
      ? { groupKeyByOrigin: form.groupKeyByOrigin }
      : {}),
    singleFlight: form.singleFlight,
    scopes,
  };
}

/** A canvas node as the suggestions read it. */
export interface TriggerNodeLike {
  category?: string;
  eventParams?: Record<string, string> | null;
}

/**
 * `{{trigger.*}}` fields the group key can use: the subject, and every event
 * param a trigger node of this pipeline declares (`trigger.params.<name>`).
 */
export function groupKeySuggestions(nodes: TriggerNodeLike[]): string[] {
  const out = new Set<string>(['{{trigger.subject.assetId}}', '{{trigger.subject.entityId}}']);
  for (const node of nodes) {
    if (node.category !== 'trigger') continue;
    for (const name of Object.keys(node.eventParams ?? {})) {
      out.add(`{{trigger.params.${name}}}`);
    }
  }
  return [...out];
}

/** A byte count as an amount and a unit key (`B`, `KIB`, `MIB`) for `STATE.SIZE_*`. */
export function stateBytes(bytes: number | undefined): {
  amount: string;
  unit: 'B' | 'KIB' | 'MIB';
} {
  const value = bytes ?? 0;
  if (value >= 1024 * 1024) return { amount: (value / (1024 * 1024)).toFixed(1), unit: 'MIB' };
  if (value >= 1024) return { amount: (value / 1024).toFixed(1), unit: 'KIB' };
  return { amount: String(value), unit: 'B' };
}
