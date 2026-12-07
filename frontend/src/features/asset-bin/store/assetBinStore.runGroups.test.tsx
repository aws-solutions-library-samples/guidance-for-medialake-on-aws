/**
 * The active run group (view state) and the move of the run list to the server: the
 * store keeps only the group just launched, never persists a run list, and still loads
 * a profile saved when it did.
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { useActiveRunGroup, useAssetBinActions, useAssetBinItems } from './assetBinStore';

function useRuns() {
  return { active: useActiveRunGroup(), items: useAssetBinItems(), actions: useAssetBinActions() };
}

let identity = 0;
const fresh = (actions: ReturnType<typeof useAssetBinActions>) => {
  identity += 1;
  actions.setProfileId(`u${identity}`, 't1');
};

const group = (n: number) => ({
  runGroupId: `rg-${n}`,
  pipelineId: 'p-1',
  pipelineName: 'Social-Reframe',
  totalSubjects: n,
});

describe('active run group', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('a launch becomes the active group, with a start time', () => {
    const { result } = renderHook(useRuns);
    act(() => fresh(result.current.actions));
    act(() => result.current.actions.setActiveRunGroup(group(1)));
    expect(result.current.active?.runGroupId).toBe('rg-1');
    expect(typeof result.current.active?.startedAt).toBe('number');
    act(() => result.current.actions.clearActiveRunGroup());
    expect(result.current.active).toBeNull();
  });

  it('never persists run groups: the run list is the server’s', () => {
    const { result } = renderHook(useRuns);
    act(() => result.current.actions.setProfileId('persist-a', 'tenant-p'));
    act(() => result.current.actions.setActiveRunGroup(group(7)));
    act(() =>
      result.current.actions.addItem({
        ref: { kind: 'asset', assetId: 'a-1' },
        display: { name: 'a.mp4', type: 'video' },
      })
    );
    expect(Object.values(localStorage).join('')).not.toContain('rg-7');
    act(() => result.current.actions.setProfileId('persist-b', 'tenant-p'));
    expect(result.current.active).toBeNull();
  });
});
