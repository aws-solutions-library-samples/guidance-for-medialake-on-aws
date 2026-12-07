/**
 * Asset Discriminated Union Property Tests
 *
 * Property-based tests using fast-check to verify that the Asset discriminated
 * union correctly narrows typeMetadata based on the `type` discriminant field.
 *
 * Asset discriminated union narrowing
 */

import { describe, it, expect } from 'vitest';
import fc from 'fast-check';

import type {
  Asset,
  AssetBase,
  AssetType,
  AssetStatus,
  AssetPermissions,
  VideoAsset,
  ImageAsset,
  AudioAsset,
  GenericAsset,
  VideoMetadata,
  ImageMetadata,
  AudioMetadata,
} from '../asset.types';

// fast-check Arbitraries

/**
 * Arbitrary for AssetStatus
 */
const arbAssetStatus: fc.Arbitrary<AssetStatus> = fc.constantFrom(
  'draft',
  'uploading',
  'processing',
  'active',
  'published',
  'in_review',
  'approved',
  'quarantined',
  'archived',
  'deleted',
  'error'
);

/**
 * Arbitrary for AssetPermissions
 */
const arbAssetPermissions: fc.Arbitrary<AssetPermissions> = fc.record({
  canEdit: fc.boolean(),
  canDelete: fc.boolean(),
  canShare: fc.boolean(),
  canDownload: fc.boolean(),
  editableFields: fc.array(fc.string({ minLength: 1, maxLength: 20 }), { maxLength: 5 }),
});

/**
 * Arbitrary for the common AssetBase fields (excluding `type` and `typeMetadata`).
 */
const arbAssetBase: fc.Arbitrary<Omit<AssetBase, 'type'>> = fc.record({
  assetId: fc.uuid(),
  tenantId: fc.uuid(),
  name: fc.string({ minLength: 1, maxLength: 100 }),
  mimeType: fc.constantFrom('video/mp4', 'image/png', 'audio/mp3', 'application/pdf', 'model/gltf'),
  url: fc.webUrl(),
  thumbnailUrl: fc.option(fc.webUrl(), { nil: undefined }),
  size: fc.nat({ max: 1_000_000_000 }),
  createdAt: fc
    .integer({ min: 946684800000, max: 4102444800000 })
    .map((ts) => new Date(ts).toISOString()),
  updatedAt: fc
    .integer({ min: 946684800000, max: 4102444800000 })
    .map((ts) => new Date(ts).toISOString()),
  createdBy: fc.uuid(),
  status: arbAssetStatus,
  permissions: arbAssetPermissions,
  version: fc.option(fc.string({ minLength: 1, maxLength: 10 }), { nil: undefined }),
  collectionId: fc.option(fc.uuid(), { nil: undefined }),
  collectionName: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
});

// Type-specific metadata arbitraries

const arbVideoMetadata: fc.Arbitrary<VideoMetadata> = fc.record({
  duration: fc.option(fc.double({ min: 0, max: 86400, noNaN: true }), { nil: undefined }),
  width: fc.option(fc.nat({ max: 7680 }), { nil: undefined }),
  height: fc.option(fc.nat({ max: 4320 }), { nil: undefined }),
  frameRate: fc.option(fc.double({ min: 1, max: 240, noNaN: true }), { nil: undefined }),
  codec: fc.option(fc.constantFrom('H.264', 'H.265', 'VP9', 'AV1'), { nil: undefined }),
});

const arbImageMetadata: fc.Arbitrary<ImageMetadata> = fc.record({
  width: fc.option(fc.nat({ max: 20000 }), { nil: undefined }),
  height: fc.option(fc.nat({ max: 20000 }), { nil: undefined }),
  colorSpace: fc.option(fc.constantFrom('sRGB', 'Adobe RGB', 'P3', 'ProPhoto'), { nil: undefined }),
  dpi: fc.option(fc.nat({ max: 1200 }), { nil: undefined }),
});

const arbAudioMetadata: fc.Arbitrary<AudioMetadata> = fc.record({
  duration: fc.option(fc.double({ min: 0, max: 86400, noNaN: true }), { nil: undefined }),
  sampleRate: fc.option(fc.constantFrom(22050, 44100, 48000, 96000), { nil: undefined }),
  channels: fc.option(fc.constantFrom(1, 2, 6, 8), { nil: undefined }),
  bitrate: fc.option(fc.nat({ max: 320000 }), { nil: undefined }),
});

const arbGenericMetadata: fc.Arbitrary<Record<string, unknown>> = fc.dictionary(
  fc.string({ minLength: 1, maxLength: 20 }),
  fc.oneof(fc.string(), fc.double({ noNaN: true }), fc.boolean(), fc.constant(null))
);

// Asset variant arbitraries

const arbVideoAsset: fc.Arbitrary<VideoAsset> = fc
  .tuple(arbAssetBase, fc.option(arbVideoMetadata, { nil: undefined }))
  .map(([base, typeMetadata]) => ({
    ...base,
    type: 'video' as const,
    typeMetadata,
  }));

const arbImageAsset: fc.Arbitrary<ImageAsset> = fc
  .tuple(arbAssetBase, fc.option(arbImageMetadata, { nil: undefined }))
  .map(([base, typeMetadata]) => ({
    ...base,
    type: 'image' as const,
    typeMetadata,
  }));

const arbAudioAsset: fc.Arbitrary<AudioAsset> = fc
  .tuple(arbAssetBase, fc.option(arbAudioMetadata, { nil: undefined }))
  .map(([base, typeMetadata]) => ({
    ...base,
    type: 'audio' as const,
    typeMetadata,
  }));

/**
 * All AssetType values that are NOT video, image, or audio.
 */
const genericAssetTypes: Exclude<AssetType, 'video' | 'image' | 'audio'>[] = [
  '3d',
  'pdf',
  'cad',
  'vector',
  'code',
  'archive',
  'document',
  'unknown',
];

const arbGenericAsset: fc.Arbitrary<GenericAsset> = fc
  .tuple(
    arbAssetBase,
    fc.constantFrom(...genericAssetTypes),
    fc.option(arbGenericMetadata, { nil: undefined })
  )
  .map(([base, type, typeMetadata]) => ({
    ...base,
    type,
    typeMetadata,
  }));

/**
 * Arbitrary that generates any Asset variant with equal probability.
 */
const arbAsset: fc.Arbitrary<Asset> = fc.oneof(
  arbVideoAsset,
  arbImageAsset,
  arbAudioAsset,
  arbGenericAsset
);

// Helpers

/**
 * Checks that every own key of `obj` is one of the `allowedKeys`.
 * Returns true for undefined values (metadata is optional).
 */
function hasOnlyKeys(obj: object | undefined, allowedKeys: string[]): boolean {
  if (obj === undefined) return true;
  return Object.keys(obj).every((key) => allowedKeys.includes(key));
}

const VIDEO_METADATA_KEYS = ['duration', 'width', 'height', 'frameRate', 'codec'];
const IMAGE_METADATA_KEYS = ['width', 'height', 'colorSpace', 'dpi'];
const AUDIO_METADATA_KEYS = ['duration', 'sampleRate', 'channels', 'bitrate'];

// Tests

describe('Asset Discriminated Union Property Tests', () => {
  /**
   * Asset discriminated union narrowing
   *
   * For any Asset object, narrowing on the `type` field SHALL make
   * `typeMetadata` typed with the correct shape:
   * - 'video' → VideoMetadata | undefined
   * - 'image' → ImageMetadata | undefined
   * - 'audio' → AudioMetadata | undefined
   * - all others → Record<string, unknown> | undefined
   */
  it('should narrow typeMetadata to the correct shape based on asset type', () => {
    fc.assert(
      fc.property(arbAsset, (asset: Asset) => {
        switch (asset.type) {
          case 'video': {
            // TypeScript narrows asset to VideoAsset here
            // typeMetadata is VideoMetadata | undefined
            const metadata = asset.typeMetadata;
            if (metadata !== undefined) {
              expect(hasOnlyKeys(metadata, VIDEO_METADATA_KEYS)).toBe(true);
              // Verify each field is the correct type when present
              if (metadata.duration !== undefined) expect(typeof metadata.duration).toBe('number');
              if (metadata.width !== undefined) expect(typeof metadata.width).toBe('number');
              if (metadata.height !== undefined) expect(typeof metadata.height).toBe('number');
              if (metadata.frameRate !== undefined)
                expect(typeof metadata.frameRate).toBe('number');
              if (metadata.codec !== undefined) expect(typeof metadata.codec).toBe('string');
            }
            break;
          }
          case 'image': {
            // TypeScript narrows asset to ImageAsset here
            // typeMetadata is ImageMetadata | undefined
            const metadata = asset.typeMetadata;
            if (metadata !== undefined) {
              expect(hasOnlyKeys(metadata, IMAGE_METADATA_KEYS)).toBe(true);
              if (metadata.width !== undefined) expect(typeof metadata.width).toBe('number');
              if (metadata.height !== undefined) expect(typeof metadata.height).toBe('number');
              if (metadata.colorSpace !== undefined)
                expect(typeof metadata.colorSpace).toBe('string');
              if (metadata.dpi !== undefined) expect(typeof metadata.dpi).toBe('number');
            }
            break;
          }
          case 'audio': {
            // TypeScript narrows asset to AudioAsset here
            // typeMetadata is AudioMetadata | undefined
            const metadata = asset.typeMetadata;
            if (metadata !== undefined) {
              expect(hasOnlyKeys(metadata, AUDIO_METADATA_KEYS)).toBe(true);
              if (metadata.duration !== undefined) expect(typeof metadata.duration).toBe('number');
              if (metadata.sampleRate !== undefined)
                expect(typeof metadata.sampleRate).toBe('number');
              if (metadata.channels !== undefined) expect(typeof metadata.channels).toBe('number');
              if (metadata.bitrate !== undefined) expect(typeof metadata.bitrate).toBe('number');
            }
            break;
          }
          default: {
            // TypeScript narrows asset to GenericAsset here
            // typeMetadata is Record<string, unknown> | undefined
            const metadata = asset.typeMetadata;
            if (metadata !== undefined) {
              // Generic metadata is a plain object — verify it's an object
              expect(typeof metadata).toBe('object');
              expect(metadata).not.toBeNull();
            }
            // Verify the type is one of the non-media types
            expect([
              '3d',
              'pdf',
              'cad',
              'vector',
              'code',
              'archive',
              'document',
              'unknown',
            ]).toContain(asset.type);
            break;
          }
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Supplementary property: for any VideoAsset, narrowing on type === 'video'
   * gives access to VideoMetadata fields without type errors.
   */
  it('should narrow VideoAsset typeMetadata to VideoMetadata', () => {
    fc.assert(
      fc.property(arbVideoAsset, (asset: Asset) => {
        if (asset.type === 'video') {
          const metadata = asset.typeMetadata;
          if (metadata !== undefined) {
            expect(hasOnlyKeys(metadata, VIDEO_METADATA_KEYS)).toBe(true);
          }
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Supplementary property: for any ImageAsset, narrowing on type === 'image'
   * gives access to ImageMetadata fields without type errors.
   */
  it('should narrow ImageAsset typeMetadata to ImageMetadata', () => {
    fc.assert(
      fc.property(arbImageAsset, (asset: Asset) => {
        if (asset.type === 'image') {
          const metadata = asset.typeMetadata;
          if (metadata !== undefined) {
            expect(hasOnlyKeys(metadata, IMAGE_METADATA_KEYS)).toBe(true);
          }
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Supplementary property: for any AudioAsset, narrowing on type === 'audio'
   * gives access to AudioMetadata fields without type errors.
   */
  it('should narrow AudioAsset typeMetadata to AudioMetadata', () => {
    fc.assert(
      fc.property(arbAudioAsset, (asset: Asset) => {
        if (asset.type === 'audio') {
          const metadata = asset.typeMetadata;
          if (metadata !== undefined) {
            expect(hasOnlyKeys(metadata, AUDIO_METADATA_KEYS)).toBe(true);
          }
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Supplementary property: for any GenericAsset, typeMetadata is
   * Record<string, unknown> | undefined.
   */
  it('should type GenericAsset typeMetadata as Record<string, unknown> | undefined', () => {
    fc.assert(
      fc.property(arbGenericAsset, (asset: Asset) => {
        if (asset.type !== 'video' && asset.type !== 'image' && asset.type !== 'audio') {
          const metadata = asset.typeMetadata;
          if (metadata !== undefined) {
            expect(typeof metadata).toBe('object');
            expect(metadata).not.toBeNull();
          }
          expect(genericAssetTypes).toContain(asset.type);
        }
      }),
      { numRuns: 100 }
    );
  });
});
