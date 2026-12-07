/**
 * The panel draft: baseline building, every reducer action and the selectors.
 */

import { describe, it, expect } from 'vitest';
import type { NodeFieldDescriptor } from '../../../api/nodeTypes';
import {
  buildBaseline,
  changedFromDefault,
  changedStepSettings,
  initPanelState,
  panelReducer,
  unsavedChanges,
  unsavedCount,
  type PanelNodeData,
  type PanelState,
} from '../panelDraft';

const execution: NodeFieldDescriptor = {
  name: 'execution',
  type: 'select',
  label: 'Execution',
  required: false,
  options: [
    { value: 'async', label: 'Separate job' },
    { value: 'sync', label: 'Inline' },
  ],
  derived: {
    rules: [
      {
        when: {
          all: [
            { field: 'modality', equals: 'text' },
            { field: 'model.kind', equals: 'providerModel' },
          ],
        },
        value: 'sync',
        reason: 'Text on a pinned model answers inline',
      },
    ],
    otherwise: { value: 'async', reason: 'Everything else runs as a job' },
    shownUnder: 'modality',
  },
} as NodeFieldDescriptor;

const PARAMS: NodeFieldDescriptor[] = [
  {
    name: 'modality',
    type: 'select',
    label: 'Modality',
    required: true,
    default: 'image',
    options: [
      { value: 'image', label: 'Image' },
      { value: 'text', label: 'Text' },
    ],
    face: true,
  } as NodeFieldDescriptor,
  {
    name: 'model',
    type: 'model_reference',
    label: 'Model',
    required: true,
    default: { kind: 'providerModel', providerId: 'bedrock' },
  } as NodeFieldDescriptor,
  execution,
  { name: 'text', type: 'textarea', label: 'Text', required: false } as NodeFieldDescriptor,
  {
    name: 'category',
    type: 'select',
    label: 'Category',
    required: false,
    options: [],
  } as NodeFieldDescriptor,
  {
    name: 'subcategories',
    type: 'multiselect',
    label: 'Subcategories',
    required: false,
    options: [],
    dependsOn: 'category',
  } as NodeFieldDescriptor,
];

const NODE: PanelNodeData = {
  label: 'Embed proxy',
  alias: 'embed_proxy',
  version: '2.0.0',
  configuration: { modality: 'image', join_policy: 'all_done', stale_copy: 1 },
  fieldValues: { modality: 'text', on_failure: 'continue', subcategories: ['a'] },
  faceOverrides: { text: true },
  sourcePresetId: 'p1',
  sourcePresetVersion: '1.0.0',
  sourcePresetRevision: null,
  sourcePresetOrigin: 'system',
};

function state(): PanelState {
  return initPanelState(NODE, PARAMS);
}

describe('buildBaseline', () => {
  it('reads both parameter copies, fieldValues winning, with defaults under them', () => {
    const b = buildBaseline(NODE, PARAMS);
    expect(b.params.modality).toBe('text');
    expect(b.params.stale_copy).toBe(1);
    expect(b.params.model).toEqual({ kind: 'providerModel', providerId: 'bedrock' });
  });

  it('lifts join_policy and on_failure out of the parameters into the step', () => {
    const b = buildBaseline(NODE, PARAMS);
    expect(b.step.joinPolicy).toBe('all_done');
    expect(b.step.onFailure).toBe('continue');
    expect(b.params).not.toHaveProperty('join_policy');
    expect(b.params).not.toHaveProperty('on_failure');
  });

  it('reads a stored default policy as "default" (null)', () => {
    const b = buildBaseline(
      {
        ...NODE,
        configuration: { join_policy: 'all_success' },
        fieldValues: { on_failure: 'fail' },
      },
      PARAMS
    );
    expect(b.step.joinPolicy).toBeNull();
    expect(b.step.onFailure).toBeNull();
  });

  it('computes derived parameters from the stored values', () => {
    expect(buildBaseline(NODE, PARAMS).params.execution).toBe('sync');
  });

  it('carries the label, alias, pins, version and preset lineage', () => {
    const b = buildBaseline(NODE, PARAMS);
    expect(b.step).toMatchObject({ label: 'Embed proxy', alias: 'embed_proxy' });
    expect(b.pins).toEqual({ text: true });
    expect(b.version).toBe('2.0.0');
    expect(b.preset).toEqual({
      sourcePresetId: 'p1',
      sourcePresetVersion: '1.0.0',
      sourcePresetRevision: null,
      sourcePresetOrigin: 'system',
    });
  });

  it('derives an alias from the label when the node has none', () => {
    expect(buildBaseline({ ...NODE, alias: undefined }, PARAMS).step.alias).toBe('embed_proxy');
  });
});

describe('panelReducer', () => {
  it('setParam recomputes derived values', () => {
    const next = panelReducer(state(), { type: 'setParam', name: 'modality', value: 'image' });
    expect(next.draft.params.execution).toBe('async');
  });

  it('setParam clears a multiselect that depends on the changed field', () => {
    const next = panelReducer(state(), { type: 'setParam', name: 'category', value: 'news' });
    expect(next.draft.params.subcategories).toEqual([]);
  });

  it('useDefault writes the default value, and removes a key that has none', () => {
    let next = panelReducer(state(), { type: 'useDefault', name: 'modality' });
    expect(next.draft.params.modality).toBe('image');
    next = panelReducer(panelReducer(next, { type: 'setParam', name: 'text', value: 'hello' }), {
      type: 'useDefault',
      name: 'text',
    });
    expect(next.draft.params).not.toHaveProperty('text');
  });

  it('setStep patches the step and leaves the parameters alone', () => {
    const before = state();
    const next = panelReducer(before, { type: 'setStep', patch: { joinPolicy: null } });
    expect(next.draft.step.joinPolicy).toBeNull();
    expect(next.draft.params).toBe(before.draft.params);
  });

  it('togglePin keeps overrides only', () => {
    // `modality` ships face: true. Hiding it is an override; showing it again drops it.
    let next = panelReducer(state(), { type: 'togglePin', name: 'modality' });
    expect(next.draft.pins).toEqual({ text: true, modality: false });
    next = panelReducer(next, { type: 'togglePin', name: 'modality' });
    expect(next.draft.pins).toEqual({ text: true });
    // `text` ships face: false and is pinned; unpinning returns it to the manifest.
    next = panelReducer(next, { type: 'togglePin', name: 'text' });
    expect(next.draft.pins).toEqual({});
  });

  it('resetPins restores every manifest default', () => {
    expect(panelReducer(state(), { type: 'resetPins' }).draft.pins).toEqual({});
  });

  it('resetNodeDefaults restores the manifest defaults and clears the preset lineage', () => {
    const next = panelReducer(state(), { type: 'resetNodeDefaults' });
    expect(next.draft.params.modality).toBe('image');
    expect(next.draft.params).not.toHaveProperty('stale_copy');
    expect(next.draft.params.execution).toBe('async');
    expect(next.draft.preset).toBeNull();
    // Step settings are not node parameters.
    expect(next.draft.step.joinPolicy).toBe('all_done');
  });

  it('applyPreset fills the parameters and records the lineage', () => {
    const provenance = {
      sourcePresetId: 'p2',
      sourcePresetVersion: null,
      sourcePresetRevision: 3,
      sourcePresetOrigin: 'tenant' as const,
    };
    const partial = panelReducer(state(), {
      type: 'applyPreset',
      configuration: { modality: 'image' },
      partial: true,
      provenance,
    });
    expect(partial.draft.params.modality).toBe('image');
    expect(partial.draft.params.stale_copy).toBe(1);
    expect(partial.draft.params.execution).toBe('async');
    expect(partial.draft.preset).toEqual(provenance);

    const whole = panelReducer(state(), {
      type: 'applyPreset',
      configuration: { modality: 'image' },
      partial: false,
      provenance,
    });
    expect(whole.draft.params).not.toHaveProperty('stale_copy');
  });

  it('stageVersion drops parameters and pins the target does not declare', () => {
    const target: NodeFieldDescriptor[] = [
      PARAMS[0],
      {
        name: 'dimension',
        type: 'number',
        label: 'Dimension',
        required: false,
        default: 512,
      } as NodeFieldDescriptor,
    ];
    const next = panelReducer(state(), {
      type: 'stageVersion',
      version: '3.0.0',
      parameters: target,
    });
    expect(next.draft.version).toBe('3.0.0');
    expect(Object.keys(next.draft.params).sort()).toEqual(['dimension', 'modality']);
    expect(next.draft.params.dimension).toBe(512);
    expect(next.draft.pins).toEqual({});
    expect(next.parameters).toEqual(target);
  });

  it('revert returns to the baseline', () => {
    const changed = panelReducer(state(), { type: 'setParam', name: 'modality', value: 'image' });
    const reverted = panelReducer(changed, { type: 'revert' });
    expect(reverted.draft).toBe(reverted.baseline);
  });
});

describe('selectors', () => {
  it('counts every unsaved change but not derived parameters', () => {
    let s = state();
    expect(unsavedCount(s)).toBe(0);
    s = panelReducer(s, { type: 'setParam', name: 'modality', value: 'image' }); // execution changes too
    s = panelReducer(s, { type: 'setStep', patch: { onFailure: null } });
    s = panelReducer(s, { type: 'togglePin', name: 'modality' });
    expect(unsavedChanges(s)).toEqual([
      { scope: 'param', key: 'modality' },
      { scope: 'step', key: 'onFailure' },
      { scope: 'pin', key: 'modality' },
    ]);
  });

  it('counts a value set back to its baseline as no change', () => {
    let s = state();
    s = panelReducer(s, { type: 'setParam', name: 'modality', value: 'image' });
    s = panelReducer(s, { type: 'setParam', name: 'modality', value: 'text' });
    expect(unsavedCount(s)).toBe(0);
  });

  it('lists the parameters that differ from their default', () => {
    expect(changedFromDefault({ modality: 'text', execution: 'sync', text: '' }, PARAMS)).toEqual([
      'modality',
    ]);
  });

  it('lists the step settings that differ from their default', () => {
    const step = {
      label: 'x',
      alias: 'x',
      joinPolicy: null,
      onFailure: 'continue',
      maxAttempts: null,
      intervalSeconds: null,
      backoffRate: null,
      timeoutSeconds: null,
      compute: null,
      note: null,
    };
    expect(changedStepSettings(step)).toEqual(['onFailure']);
    expect(
      changedStepSettings({
        ...step,
        maxAttempts: 5,
        timeoutSeconds: 300,
        compute: { profile: 'VCPU_2' },
        note: 'n',
      })
    ).toEqual(['onFailure', 'maxAttempts', 'timeoutSeconds', 'compute', 'note']);
  });
});

describe('usePanelDraft', () => {
  it('builds the baseline once and counts unsaved changes as the draft moves', async () => {
    const { renderHook, act } = await import('@testing-library/react');
    const { usePanelDraft } = await import('../usePanelDraft');
    const { result, rerender } = renderHook(({ data }) => usePanelDraft(data, PARAMS), {
      initialProps: { data: NODE },
    });
    expect(result.current.unsaved).toBe(0);
    act(() => result.current.dispatch({ type: 'setParam', name: 'modality', value: 'image' }));
    expect(result.current.unsaved).toBe(1);
    // A store update while the panel is open does not rebuild the baseline under the user.
    rerender({ data: { ...NODE, label: 'Renamed elsewhere' } });
    expect(result.current.state.baseline.step.label).toBe('Embed proxy');
    expect(result.current.unsaved).toBe(1);
  });
});
