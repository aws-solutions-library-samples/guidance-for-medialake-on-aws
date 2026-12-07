import { describe, expect, it } from 'vitest';
import { deckStorageTier, locationStorageTier } from '../deck-utils';

const rep = (
  ...locations: Array<{
    storageClass?: string;
    storageStatus?: string;
    accessTier?: string;
    tierTag?: string;
    restoreExpiry?: string;
  }>
) => ({ components: [{ locations }] });

describe('deckStorageTier', () => {
  it('reads the three storage tiers from the class', () => {
    expect(deckStorageTier(rep({ storageClass: 'STANDARD' }))).toBe('online');
    expect(deckStorageTier(rep({ storageClass: 'INTELLIGENT_TIERING' }))).toBe('online');
    expect(deckStorageTier(rep({ storageClass: 'GLACIER_IR', storageStatus: 'available' }))).toBe(
      'nearline'
    );
    expect(deckStorageTier(rep({ storageClass: 'STANDARD_IA' }))).toBe('nearline');
    expect(deckStorageTier(rep({ storageClass: 'GLACIER', storageStatus: 'available' }))).toBe(
      'offline'
    );
  });

  it('reads Intelligent-Tiering archive access tiers as offline', () => {
    expect(
      locationStorageTier({ storageClass: 'INTELLIGENT_TIERING', accessTier: 'ARCHIVE_ACCESS' })
    ).toBe('offline');
    expect(
      locationStorageTier({ storageClass: 'INTELLIGENT_TIERING', accessTier: 'FREQUENT_ACCESS' })
    ).toBe('online');
  });

  it('layers the retrieval states and honours the expiry', () => {
    expect(
      deckStorageTier(rep({ storageClass: 'DEEP_ARCHIVE', storageStatus: 'restore_initiated' }))
    ).toBe('retrieving');
    expect(
      deckStorageTier(
        rep({
          storageClass: 'GLACIER',
          storageStatus: 'restore_completed',
          restoreExpiry: '2999-01-01T00:00:00Z',
        })
      )
    ).toBe('retrieved');
    expect(
      deckStorageTier(
        rep({
          storageClass: 'GLACIER',
          storageStatus: 'restore_completed',
          restoreExpiry: '2000-01-01T00:00:00Z',
        })
      )
    ).toBe('offline');
  });

  it('shows a colder move queued for the lifecycle rule', () => {
    expect(deckStorageTier(rep({ storageClass: 'STANDARD', tierTag: 'DEEP_ARCHIVE' }))).toBe(
      'queued'
    );
    // The tag matching the class means the rule already landed.
    expect(deckStorageTier(rep({ storageClass: 'DEEP_ARCHIVE', tierTag: 'DEEP_ARCHIVE' }))).toBe(
      'offline'
    );
  });

  it('takes the worst state across components', () => {
    expect(
      deckStorageTier(
        rep(
          { storageClass: 'STANDARD' },
          { storageClass: 'GLACIER', storageStatus: 'restore_completed' }
        )
      )
    ).toBe('retrieved');
    expect(deckStorageTier(rep({ storageClass: 'STANDARD' }, { storageClass: 'GLACIER_IR' }))).toBe(
      'nearline'
    );
    expect(deckStorageTier({ components: [] })).toBe('online');
  });
});
