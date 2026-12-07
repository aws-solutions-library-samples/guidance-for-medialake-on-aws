/**
 * The node settings panel's draft: everything the user changes, in one place, until
 * Save commits it to the canvas as one undo step.
 *
 * The panel opens on a **baseline** built from the canvas node and its node
 * version, and edits a **draft** of the same shape. Nothing here touches the store;
 * `panelCommit.ts` turns `(baseline, draft)` into a plan the store applies.
 *
 * Rules the reducer keeps:
 *
 * - **One parameter store.** A canvas node holds its parameters twice
 *   (`data.configuration` and `data.fieldValues`, design E32). The baseline reads
 *   both, `fieldValues` winning, and lifts `join_policy` and `on_failure` out of them
 *   into `step`, where the Settings tab edits them.
 * - **Defaults stay materialized.** Node parameters start from the manifest
 *   defaults under the stored values, and Use default writes the default value,
 *   as the form does today. "Unset" belongs to step settings only.
 * - **Derived parameters are recomputed on every change** and never edited.
 * - **Pins hold overrides only**: a pin equal to the manifest's `face` is dropped.
 * - A `multiselect` whose `dependsOn` field changed is cleared, as the old form did.
 */

import {
  parameterDefaults,
  type MultiselectFieldDescriptor,
  type NodeFieldDescriptor,
} from '../../api/nodeTypes';
import { applyPresetConfiguration, type PresetProvenance } from '../../api/presetTypes';
import type { NodeData } from '../../types';
import {
  DEFAULT_JOIN_POLICY,
  DEFAULT_ON_FAILURE,
  JOIN_POLICY_KEY,
  ON_FAILURE_KEY,
} from '../../utils/joinPolicy';
import { effectiveAlias } from '../../utils/reAlias';
import { STATE_DOCUMENTS_KEY, stateDocuments } from '../../utils/nodeState';
import { derive, parseDerived, type DerivedSpec } from '../../utils/nodeConditions';

/** Step settings the panel edits. `null` means "the default", which is never written. */
/** The sizing keys a step may override, without its type and time limit. */
export interface StepComputeChoice {
  profile?: string;
  vcpu?: number;
  memoryMb?: number;
}

/** The step's stored override as the panel edits it; `null` when it sets no sizing. */
export function computeChoiceOf(
  compute:
    { profile?: string | null; vcpu?: number | null; memoryMb?: number | null } | null | undefined
): StepComputeChoice | null {
  if (!compute) return null;
  const out: StepComputeChoice = {};
  if (compute.profile) out.profile = compute.profile;
  if (typeof compute.vcpu === 'number') out.vcpu = compute.vcpu;
  if (typeof compute.memoryMb === 'number') out.memoryMb = compute.memoryMb;
  return Object.keys(out).length > 0 ? out : null;
}

export interface PanelStep {
  label: string;
  alias: string;
  joinPolicy: string | null;
  onFailure: string | null;
  /** `null`: inherit (the pipeline's, else the node's). */
  maxAttempts: number | null;
  /** `null`: 30 seconds. */
  intervalSeconds: number | null;
  /** `null`: 2. */
  backoffRate: number | null;
  /** `null`: the node's own time limit. */
  timeoutSeconds: number | null;
  /** The step's sizing override (a Lambda rung, a Fargate size); `null`: the node's own. */
  compute: StepComputeChoice | null;
  /** `null`: no note. */
  note: string | null;
  /**
   * Pipeline-state slot → document name,
   * as typed; normalized when saved. Absent or `{}`: every slot uses its own name.
   */
  stateDocuments?: Record<string, string>;
}

export interface PanelDraft {
  /** Node parameters, defaults included; derived ones recomputed on every change. */
  params: Record<string, unknown>;
  step: PanelStep;
  /** Pin overrides only; an absent key means the manifest's `face`. */
  pins: Record<string, boolean>;
  /** The node version the panel shows; a staged update changes it. */
  version: string;
  /** Preset lineage: a value records it, `null` clears it. */
  preset: PresetProvenance | null;
}

export interface PanelState {
  baseline: PanelDraft;
  draft: PanelDraft;
  /** The parameters of the version the draft shows (`draft.version`). */
  parameters: NodeFieldDescriptor[];
}

export type PanelAction =
  | { type: 'setParam'; name: string; value: unknown }
  | { type: 'useDefault'; name: string }
  | { type: 'setStep'; patch: Partial<PanelStep> }
  | { type: 'togglePin'; name: string }
  | { type: 'resetPins' }
  | { type: 'resetNodeDefaults' }
  | {
      type: 'applyPreset';
      configuration: Record<string, unknown>;
      partial: boolean;
      provenance: PresetProvenance;
    }
  | { type: 'stageVersion'; version: string; parameters: NodeFieldDescriptor[] }
  | { type: 'revert' };

/** The slice of canvas node data the baseline reads. */
export type PanelNodeData = Pick<
  NodeData,
  | 'label'
  | 'version'
  | 'fieldValues'
  | 'faceOverrides'
  | 'sourcePresetId'
  | 'sourcePresetVersion'
  | 'sourcePresetRevision'
  | 'sourcePresetOrigin'
  | 'retryPolicy'
  | 'compute'
  | 'note'
> & {
  alias?: string;
  configuration?: Record<string, unknown>;
};

// Helpers

/** Structural equality for configuration values (JSON data: no functions, no cycles). */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a)) {
    return Array.isArray(b) && a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  }
  if (typeof a === 'object') {
    if (Array.isArray(b)) return false;
    const ao = a as Record<string, unknown>;
    const bo = b as Record<string, unknown>;
    const keys = new Set([...Object.keys(ao), ...Object.keys(bo)]);
    for (const k of keys) {
      if (!sameValue(ao[k], bo[k])) return false;
    }
    return true;
  }
  return false;
}

function derivedSpecs(parameters: readonly NodeFieldDescriptor[]): [string, DerivedSpec][] {
  const out: [string, DerivedSpec][] = [];
  for (const p of parameters) {
    if (p.derived === undefined || p.derived === null) continue;
    try {
      out.push([p.name, parseDerived(p.derived)]);
    } catch {
      // A malformed spec is ignored here; the tiers report it.
    }
  }
  return out;
}

/** `params` with every derived parameter recomputed from the others. */
export function withDerived(
  params: Record<string, unknown>,
  parameters: readonly NodeFieldDescriptor[]
): Record<string, unknown> {
  const specs = derivedSpecs(parameters);
  if (specs.length === 0) return params;
  const defaults = parameterDefaults(parameters);
  const next = { ...params };
  for (const [name, spec] of specs) next[name] = derive(spec, next, defaults).value;
  return next;
}

function provenanceOf(data: PanelNodeData): PresetProvenance | null {
  if (!data.sourcePresetId || !data.sourcePresetOrigin) return null;
  return {
    sourcePresetId: data.sourcePresetId,
    sourcePresetVersion: data.sourcePresetVersion ?? null,
    sourcePresetRevision: data.sourcePresetRevision ?? null,
    sourcePresetOrigin: data.sourcePresetOrigin,
  };
}

function stepValue(raw: unknown, defaultValue: string): string | null {
  if (raw === undefined || raw === null || raw === '' || raw === defaultValue) return null;
  return String(raw);
}

function manifestFace(parameters: readonly NodeFieldDescriptor[], name: string): boolean {
  return parameters.find((p) => p.name === name)?.face === true;
}

// Baseline

/** The draft the panel opens with, from the canvas node and its version's parameters. */
export function buildBaseline(
  data: PanelNodeData,
  parameters: readonly NodeFieldDescriptor[]
): PanelDraft {
  const stored = { ...(data.configuration ?? {}), ...(data.fieldValues ?? {}) };
  const joinPolicy = stepValue(stored[JOIN_POLICY_KEY], DEFAULT_JOIN_POLICY);
  const onFailure = stepValue(stored[ON_FAILURE_KEY], DEFAULT_ON_FAILURE);
  const stateDocs = stateDocuments(stored);
  delete stored[JOIN_POLICY_KEY];
  delete stored[ON_FAILURE_KEY];
  delete stored[STATE_DOCUMENTS_KEY];

  const params = withDerived({ ...parameterDefaults(parameters), ...stored }, parameters);
  return {
    params,
    step: {
      label: data.label,
      alias: effectiveAlias({ label: data.label, alias: data.alias }),
      joinPolicy,
      onFailure,
      maxAttempts: data.retryPolicy?.maxAttempts ?? null,
      intervalSeconds: data.retryPolicy?.intervalSeconds ?? null,
      backoffRate: data.retryPolicy?.backoffRate ?? null,
      timeoutSeconds: data.compute?.timeoutSeconds ?? null,
      compute: computeChoiceOf(data.compute),
      note: data.note ?? null,
      stateDocuments: stateDocs,
    },
    pins: { ...(data.faceOverrides ?? {}) },
    version: data.version,
    preset: provenanceOf(data),
  };
}

export function initPanelState(
  data: PanelNodeData,
  parameters: readonly NodeFieldDescriptor[]
): PanelState {
  const baseline = buildBaseline(data, parameters);
  return { baseline, draft: baseline, parameters: [...parameters] };
}

// Reducer

function setParams(state: PanelState, params: Record<string, unknown>): PanelState {
  return { ...state, draft: { ...state.draft, params: withDerived(params, state.parameters) } };
}

export function panelReducer(state: PanelState, action: PanelAction): PanelState {
  const { draft, parameters } = state;
  switch (action.type) {
    case 'setParam': {
      const params = { ...draft.params, [action.name]: action.value };
      for (const p of parameters) {
        if (
          p.type === 'multiselect' &&
          (p as MultiselectFieldDescriptor).dependsOn === action.name
        ) {
          params[p.name] = [];
        }
      }
      return setParams(state, params);
    }
    case 'useDefault': {
      const params = { ...draft.params };
      const declared = parameters.find((p) => p.name === action.name);
      if (declared?.default !== undefined && declared.default !== null) {
        params[action.name] = declared.default;
      } else {
        delete params[action.name];
      }
      return setParams(state, params);
    }
    case 'setStep':
      return { ...state, draft: { ...draft, step: { ...draft.step, ...action.patch } } };
    case 'togglePin': {
      const face = manifestFace(parameters, action.name);
      const shown = draft.pins[action.name] ?? face;
      const pins = { ...draft.pins };
      if (!shown === face) delete pins[action.name];
      else pins[action.name] = !shown;
      return { ...state, draft: { ...draft, pins } };
    }
    case 'resetPins':
      return { ...state, draft: { ...draft, pins: {} } };
    case 'resetNodeDefaults':
      // The values no longer come from a preset, so its lineage goes (Q2).
      return {
        ...state,
        draft: {
          ...draft,
          params: withDerived(parameterDefaults(parameters), parameters),
          preset: null,
        },
      };
    case 'applyPreset': {
      const params = applyPresetConfiguration(
        { partial: action.partial, configuration: action.configuration },
        draft.params
      );
      return {
        ...state,
        draft: { ...draft, params: withDerived(params, parameters), preset: action.provenance },
      };
    }
    case 'stageVersion': {
      const declared = new Set(action.parameters.map((p) => p.name));
      const kept = Object.fromEntries(
        Object.entries(draft.params).filter(([name]) => declared.has(name))
      );
      const pins = Object.fromEntries(
        Object.entries(draft.pins).filter(([name]) => declared.has(name))
      );
      const params = withDerived(
        { ...parameterDefaults(action.parameters), ...kept },
        action.parameters
      );
      return {
        ...state,
        parameters: [...action.parameters],
        draft: { ...draft, version: action.version, params, pins },
      };
    }
    case 'revert':
      return { ...state, draft: state.baseline };
  }
}

// Selectors

/** One unsaved change: what the panel's "Revert N changes" counts. */
export interface DraftChange {
  scope: 'param' | 'step' | 'pin' | 'version' | 'preset';
  key: string;
}

/** Every difference between the draft and the baseline. Derived parameters are not counted. */
export function unsavedChanges(state: PanelState): DraftChange[] {
  const { baseline, draft, parameters } = state;
  const derived = new Set(derivedSpecs(parameters).map(([name]) => name));
  const changes: DraftChange[] = [];

  const paramKeys = new Set([...Object.keys(baseline.params), ...Object.keys(draft.params)]);
  for (const key of paramKeys) {
    if (derived.has(key)) continue;
    if (!sameValue(baseline.params[key], draft.params[key])) changes.push({ scope: 'param', key });
  }
  for (const key of Object.keys(draft.step) as (keyof PanelStep)[]) {
    if (baseline.step[key] !== draft.step[key]) changes.push({ scope: 'step', key });
  }
  const pinKeys = new Set([...Object.keys(baseline.pins), ...Object.keys(draft.pins)]);
  for (const key of pinKeys) {
    if (baseline.pins[key] !== draft.pins[key]) changes.push({ scope: 'pin', key });
  }
  if (baseline.version !== draft.version) changes.push({ scope: 'version', key: 'version' });
  if (!sameValue(baseline.preset, draft.preset)) changes.push({ scope: 'preset', key: 'preset' });
  return changes;
}

export function unsavedCount(state: PanelState): number {
  return unsavedChanges(state).length;
}

/** Parameters whose draft value differs from the manifest default (the Changed chips). */
/**
 * Whether `value` is the parameter's default. A number field's default can arrive as a
 * numeric string ("2048"), while the field holds 2048: those are the same, and showing
 * "Changed" and "Default: 2048" on a field holding 2048 told the reader nothing.
 */
export function isDefaultValue(param: NodeFieldDescriptor, value: unknown): boolean {
  const fallback = param.default;
  if (
    typeof value === 'number' &&
    typeof fallback === 'string' &&
    fallback.trim() !== '' &&
    Number(fallback) === value
  ) {
    return true;
  }
  return sameValue(value, fallback);
}

export function changedFromDefault(
  params: Record<string, unknown>,
  parameters: readonly NodeFieldDescriptor[]
): string[] {
  const derived = new Set(derivedSpecs(parameters).map(([name]) => name));
  return parameters
    .filter((p) => !derived.has(p.name) && p.inputMode !== 'wired')
    .filter((p) => {
      const value = params[p.name];
      // An absent value reads as the default, as conditions and the server read it.
      if (value === undefined) return false;
      if (p.default === undefined || p.default === null) {
        return value !== undefined && value !== null && value !== '';
      }
      return !isDefaultValue(p, value);
    })
    .map((p) => p.name);
}

/** Step settings that differ from their defaults (the canvas card's marker). */
export function changedStepSettings(step: PanelStep): (keyof PanelStep)[] {
  const out: (keyof PanelStep)[] = [];
  if (step.joinPolicy !== null) out.push('joinPolicy');
  if (step.onFailure !== null) out.push('onFailure');
  for (const key of ['maxAttempts', 'intervalSeconds', 'backoffRate', 'timeoutSeconds'] as const) {
    if (step[key] !== null) out.push(key);
  }
  if (step.compute !== null) out.push('compute');
  if (step.note !== null && step.note !== '') out.push('note');
  return out;
}
