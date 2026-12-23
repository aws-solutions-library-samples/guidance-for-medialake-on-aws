/**
 * The asset detail read asks for the Original (`include=externalLocations`): without it the
 * API leaves the Original out, and the Files list could not show where the file came from.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (...args: unknown[]) => get(...args) } };
});

import { fetchAsset } from '../queries';

beforeEach(() => get.mockReset());

describe('fetchAsset', () => {
  it('asks for the Original with include=externalLocations', async () => {
    get.mockResolvedValue({
      data: {
        assetId: 'a1',
        tenantId: 't',
        inventoryId: 'i',
        title: 'Clip',
        assetType: 'video',
        status: 'active',
        version: 1,
        fileSize: 1,
        createdAt: '2026-12-19T00:00:00Z',
        updatedAt: '2026-12-19T00:00:00Z',
        createdBy: 'u',
        representations: [
          {
            representationId: 'rep-1',
            purposes: ['source/original'],
            components: [
              {
                componentId: 'c-1',
                locations: [
                  { locationId: 'l-copy', origin: 'managed' },
                  { locationId: 'l-original', origin: 'external', uri: 'made-up://b/k' },
                ],
              },
            ],
          },
        ],
      },
    });

    const asset = await fetchAsset('a1');

    expect(get).toHaveBeenCalledWith('assets/a1', {
      searchParams: { include: 'externalLocations' },
    });
    const comp = asset.representations?.[0].components?.[0];
    expect(comp?.locations.map((l) => l.locationId)).toEqual(['l-copy']);
    expect(comp?.externalLocations?.map((l) => l.locationId)).toEqual(['l-original']);
  });
});
