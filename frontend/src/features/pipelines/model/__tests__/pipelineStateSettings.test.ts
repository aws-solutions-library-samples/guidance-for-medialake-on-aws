import { describe, expect, it } from 'vitest';
import {
  groupKeySuggestions,
  stateBytes,
  toStateSettings,
  toStateSettingsForm,
} from '../pipelineStateSettings';
import { toPipelineSettingsRequest } from '../pipelineSettings';

describe('pipeline state settings form', () => {
  it('turns state off as null and a disabled default on read', () => {
    const form = toStateSettingsForm(null);
    expect(form.enabled).toBe(false);
    expect(toStateSettings(form)).toBeNull();
  });

  it('round-trips a stored block and keeps per-origin overrides', () => {
    const stored = {
      epoch: 2,
      partitions: 8,
      groupKey: '{{trigger.subject.assetId}}',
      groupKeyByOrigin: { schedule: null },
      singleFlight: true,
      scopes: { pipeline: { ttlDays: 30, maxDocumentBytes: 131072 }, step: { ttlDays: 7 } },
    };
    const back = toStateSettings(toStateSettingsForm(stored));
    expect(back).toEqual({
      epoch: 2,
      partitions: 8,
      groupKey: '{{trigger.subject.assetId}}',
      groupKeyByOrigin: { schedule: null },
      singleFlight: true,
      scopes: {
        pipeline: { ttlDays: 30, maxDocumentBytes: 131072 },
        step: { ttlDays: 7, maxDocumentBytes: 4 * 1024 * 1024 },
      },
    });
  });

  it('raises the epoch once when a reset is pending', () => {
    const form = { ...toStateSettingsForm({ epoch: 3, scopes: { pipeline: {} } }) };
    form.resetOnNextDeploy = true;
    expect(toStateSettings(form)?.epoch).toBe(4);
  });

  it('suggests the subject and every trigger event param', () => {
    expect(
      groupKeySuggestions([
        { category: 'trigger', eventParams: { source_asset_id: '$.detail.x' } },
        { category: 'flow', eventParams: { ignored: '$.y' } },
      ])
    ).toEqual([
      '{{trigger.subject.assetId}}',
      '{{trigger.subject.entityId}}',
      '{{trigger.params.source_asset_id}}',
    ]);
  });

  it('carries settings.state through a canvas Save', () => {
    const state = { epoch: 1, scopes: { pipeline: {} } };
    expect(toPipelineSettingsRequest({ retryAttempts: 2, state, identity: null })).toEqual({
      retryAttempts: 2,
      state,
    });
  });

  it('carries settings.parallelBranches through a canvas Save', () => {
    expect(toPipelineSettingsRequest({ parallelBranches: true, identity: null })).toEqual({
      parallelBranches: true,
    });
  });

  it('sizes bytes with a unit key', () => {
    expect(stateBytes(512)).toEqual({ amount: '512', unit: 'B' });
    expect(stateBytes(2048)).toEqual({ amount: '2.0', unit: 'KIB' });
    expect(stateBytes(3 * 1024 * 1024)).toEqual({ amount: '3.0', unit: 'MIB' });
  });
});
