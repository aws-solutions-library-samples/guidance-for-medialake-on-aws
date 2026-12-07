/**
 * The card art's cue fields for a guest start and a story's range: `cueFields`,
 * `entityCardArt` and `playableArtData` carry `cueRangeStartSeconds`, `cueGuestSeconds`
 * and `cueRangeKind` so the card and hero players open at the guest and mark the whole
 * range.
 */
import { describe, expect, it } from 'vitest';

import type { Entity } from '../../types';
import { cueFields, entityCardArt, playableArtData } from '../entityCard';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'ent-1',
    entityTypeId: 'interview',
    name: 'Interview',
    aliases: [],
    externalIds: {},
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-02T00:00:00Z',
    thumbnailAssetType: 'video',
    primaryAssetId: 'hour-1',
    ...overrides,
  } as Entity;
}

describe('cueFields', () => {
  it('is unchanged without options', () => {
    expect(cueFields(100, 300, null)).toEqual({ cueSeconds: 100, cueEndSeconds: 300 });
  });

  it('cues at the guest and keeps the range start', () => {
    expect(cueFields(100, 300, null, { guest: 150 })).toEqual({
      cueSeconds: 150,
      cueEndSeconds: 300,
      cueRangeStartSeconds: 100,
      cueGuestSeconds: 150,
    });
  });

  it('ignores a guest outside (start, end)', () => {
    for (const guest of [100, 50, 300, 400, Number.NaN]) {
      expect(cueFields(100, 300, null, { guest })).toEqual({ cueSeconds: 100, cueEndSeconds: 300 });
    }
  });

  it('carries the story kind and the parts', () => {
    const parts = [
      { startSeconds: 100, endSeconds: 200 },
      { startSeconds: 250, endSeconds: 300 },
    ];
    expect(cueFields(100, 300, parts, { kind: 'story' })).toEqual({
      cueSeconds: 100,
      cueEndSeconds: 300,
      cueParts: parts,
      cueRangeKind: 'story',
    });
  });

  it('is empty without a start past the top', () => {
    expect(cueFields(0, 300, null, { guest: 10 })).toEqual({});
  });
});

describe('entityCardArt', () => {
  it("cues an interview's art at its guest's first turn", () => {
    const art = entityCardArt(
      entity({
        primaryAssetEdge: {
          relationshipId: 'rel-1',
          relationshipType: 'contains-interview',
          startTime: '00:02:42',
          endTime: '00:05:51',
          guestStartTime: '00:03:00',
        },
      }),
      null
    );
    expect(art).toMatchObject({
      kind: 'video',
      assetId: 'hour-1',
      cueSeconds: 180,
      cueEndSeconds: 351,
      cueRangeStartSeconds: 162,
      cueGuestSeconds: 180,
    });
  });

  it("marks a story's art as a story with its parts", () => {
    const art = entityCardArt(
      entity({
        entityTypeId: 'story',
        primaryAssetEdge: {
          relationshipId: 'rel-2',
          relationshipType: 'contains-story',
          startTime: 100,
          endTime: 900,
          parts: [
            { startTime: 100, endTime: 300 },
            { startTime: 600, endTime: 900 },
          ],
        },
      }),
      null
    );
    expect(art).toMatchObject({
      cueSeconds: 100,
      cueEndSeconds: 900,
      cueRangeKind: 'story',
      cueParts: [
        { startSeconds: 100, endSeconds: 300 },
        { startSeconds: 600, endSeconds: 900 },
      ],
    });
    expect(art).not.toHaveProperty('cueGuestSeconds');
  });
});

describe('playableArtData', () => {
  it('passes the range start, guest and kind through to the card data', () => {
    const data = playableArtData(
      {
        kind: 'video',
        assetId: 'hour-1',
        cueSeconds: 180,
        cueEndSeconds: 351,
        cueRangeStartSeconds: 162,
        cueGuestSeconds: 180,
        cueRangeKind: 'story',
      },
      'Title',
      null
    );
    expect(data).toMatchObject({
      cueSeconds: 180,
      cueEndSeconds: 351,
      cueRangeStartSeconds: 162,
      cueGuestSeconds: 180,
      cueRangeKind: 'story',
    });
  });
});
