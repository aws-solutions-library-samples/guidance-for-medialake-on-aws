import { describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }));

import { runGroupKeys } from './runGroups';
import { toLaunchSubject } from '../utils/toBinItem';
import type { BinItem } from '../types';

const asset: BinItem = {
  ref: { kind: 'asset', assetId: 'a-1' },
  refKey: 'ASSET#a-1',
  display: { name: 'clip.mp4', type: 'video' },
  addedAt: 1,
};
const entity: BinItem = {
  ref: { kind: 'entity', entityId: 'e-1' },
  refKey: 'ENTITY#e-1',
  display: { name: 'Jane', type: 'other', entityType: 'person' },
  addedAt: 2,
};

describe('toLaunchSubject', () => {
  it('sends an asset with its asset type', () => {
    expect(toLaunchSubject(asset)).toEqual({ kind: 'asset', assetId: 'a-1', assetType: 'video' });
  });

  it('sends an entity with its entity type', () => {
    expect(toLaunchSubject(entity)).toEqual({
      kind: 'entity',
      entityId: 'e-1',
      entityType: 'person',
    });
  });

  it('never leaks an entity id into an asset-shaped subject', () => {
    const subject = toLaunchSubject(entity);
    expect(subject).not.toHaveProperty('assetId');
    expect(subject).not.toHaveProperty('assetType');
  });
});

describe('runGroupKeys.runnable', () => {
  it('keys the eligibility query by canonical ref keys, so an asset and an entity sharing an id differ', () => {
    expect(runGroupKeys.runnable(['ASSET#a-1', 'ENTITY#a-1'], 'dev')).toEqual([
      'pipelines',
      'runnable',
      { subjectKeys: ['ASSET#a-1', 'ENTITY#a-1'], environmentId: 'dev' },
    ]);
  });
});
