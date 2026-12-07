import { describe, expect, it } from 'vitest';
import type { Entity } from '@/features/entities/types';
import { entityToBinItem } from './toBinEntity';
import { cardDataToBinItem } from './toBinItem';
import { refKey } from '@/shared/types/ref';

const entity: Entity = {
  id: 'e-1',
  entityTypeId: 'person',
  name: 'Jane Example',
  thumbnail: '/media/thumb/e-1',
  metadata: {},
  status: 'active',
  assetCount: 2,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
} as Entity;

describe('entityToBinItem', () => {
  it('maps the loaded entity model onto an entity bin item', () => {
    expect(entityToBinItem(entity)).toEqual({
      ref: { kind: 'entity', entityId: 'e-1' },
      display: {
        name: 'Jane Example',
        type: 'other',
        entityType: 'person',
        thumbnail: '/media/thumb/e-1',
      },
    });
  });

  it('keys distinctly from an asset with the same id', () => {
    const asset = cardDataToBinItem({
      id: 'e-1',
      filename: 'clip.mp4',
      type: 'video',
    } as Parameters<typeof cardDataToBinItem>[0]);
    expect(refKey(entityToBinItem(entity).ref)).toBe('ENTITY#e-1');
    expect(refKey(asset.ref)).toBe('ASSET#e-1');
  });
});
