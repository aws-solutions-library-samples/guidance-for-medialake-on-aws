/**
 * Transform Asset Property Tests
 *
 * Property-based tests using fast-check to verify that transformApiAsset
 * and transformAssetToCardData produce correct, pure, and consistent outputs
 * for all valid inputs.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  transformApiAsset,
  transformAssetToCardData,
  ASSET_TYPE_MAP,
  DEFAULT_PERMISSIONS,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import type { Asset, AssetStatus, AssetType } from '@/features/asset-detail/types';

// Arbitraries

const VALID_STATUSES: AssetStatus[] = [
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
  'error',
];

const KNOWN_ASSET_TYPES = Object.keys(ASSET_TYPE_MAP);

/** Arbitrary for ISO date strings in a reasonable range */
const isoDateArb = fc
  .integer({ min: 946684800000, max: 1893456000000 }) // 2000-01-01 to 2030-01-01
  .map((ts) => new Date(ts).toISOString());

/** Arbitrary for backend assetType — mix of known types, unknown strings, and case variants */
const assetTypeArb = fc.oneof(
  fc.constantFrom(...KNOWN_ASSET_TYPES),
  fc.constantFrom(...KNOWN_ASSET_TYPES).map((t) => t.toUpperCase()),
  fc
    .string({ minLength: 1, maxLength: 20 })
    .filter((s) => !Object.prototype.hasOwnProperty.call(Object.prototype, s.toLowerCase()))
);

/** Arbitrary for a valid BackendAssetResponse */
const backendAssetArb: fc.Arbitrary<BackendAssetResponse> = fc.record({
  assetId: fc.uuid(),
  tenantId: fc.uuid(),
  inventoryId: fc.uuid(),
  title: fc.string({ minLength: 1, maxLength: 200 }),
  assetType: assetTypeArb,
  status: fc.constantFrom(...VALID_STATUSES),
  version: fc.integer({ min: 1, max: 10000 }),
  fileSize: fc.oneof(fc.integer({ min: 0, max: 1_000_000_000 }), fc.constant(null)),
  createdAt: isoDateArb,
  updatedAt: isoDateArb,
  createdBy: fc.uuid(),
  updatedBy: fc.option(fc.uuid(), { nil: undefined }),
  tags: fc.option(fc.array(fc.string({ minLength: 1, maxLength: 50 }), { maxLength: 10 }), {
    nil: undefined,
  }),
  contentHash: fc.option(fc.string({ minLength: 32, maxLength: 64 }), { nil: undefined }),
  componentCount: fc.option(fc.integer({ min: 0, max: 100 }), { nil: undefined }),
  connectorId: fc.option(fc.uuid(), { nil: undefined }),
  classification: fc.option(
    fc.record({
      mime_type: fc.option(
        fc.constantFrom(
          'video/mp4',
          'audio/mpeg',
          'image/png',
          'application/pdf',
          'text/plain',
          'application/zip'
        ),
        { nil: undefined }
      ),
    }),
    { nil: undefined }
  ),
  collectionId: fc.option(fc.uuid(), { nil: undefined }),
  storageClass: fc.option(fc.constantFrom('STANDARD', 'GLACIER', 'DEEP_ARCHIVE'), {
    nil: undefined,
  }),
  storageStatus: fc.option(fc.constantFrom('available', 'restoring', 'archived'), {
    nil: undefined,
  }),
});

// Transform Field Mapping Completeness

describe('Transform Field Mapping Completeness', () => {
  /**
   * For any valid BackendAssetResponse, transformApiAsset must:
   * - Map title → name
   * - Map assetType → a valid AssetType (from ASSET_TYPE_MAP or 'unknown')
   * - Map fileSize → size (default 0 when null)
   * - Convert version (int) → version (string)
   * - Extract mimeType from classification.mime_type or fallback to 'application/octet-stream'
   * - Default permissions to the read-only set
   */
  it('maps all fields correctly for any valid BackendAssetResponse', () => {
    const ALL_ASSET_TYPES: AssetType[] = [
      'video',
      'audio',
      'image',
      '3d',
      'pdf',
      'cad',
      'vector',
      'code',
      'archive',
      'document',
      'timed_text',
      'project',
      'unknown',
    ];

    fc.assert(
      fc.property(backendAssetArb, (raw: BackendAssetResponse) => {
        const result = transformApiAsset(raw);

        // name === title (Req 1.1)
        expect(result.name).toBe(raw.title);

        // type is a valid AssetType (Req 1.4)
        expect(ALL_ASSET_TYPES).toContain(result.type);

        // type matches ASSET_TYPE_MAP lookup or 'unknown' (Req 1.4)
        const expectedType = ASSET_TYPE_MAP[raw.assetType?.toLowerCase()] ?? 'unknown';
        expect(result.type).toBe(expectedType);

        // size === fileSize ?? 0 (Req 1.2)
        expect(result.size).toBe(raw.fileSize ?? 0);

        // version is a string representation of the integer (Req 1.1)
        expect(result.version).toBe(String(raw.version));
        expect(typeof result.version).toBe('string');

        // mimeType fallback (Req 1.3)
        const expectedMime = raw.classification?.mime_type ?? 'application/octet-stream';
        expect(result.mimeType).toBe(expectedMime);

        // permissions default to read-only set (Req 1.5)
        expect(result.permissions).toEqual(DEFAULT_PERMISSIONS);
      }),
      { numRuns: 200 }
    );
  });
});

// Transform Purity

describe('Transform Purity', () => {
  /**
   * For any valid BackendAssetResponse:
   * - Calling transformApiAsset twice produces deeply equal outputs (referential transparency)
   * - The input object is not mutated
   * - Same properties hold for transformAssetToCardData
   */
  it('transformApiAsset is pure: idempotent output and no input mutation', () => {
    fc.assert(
      fc.property(backendAssetArb, (raw: BackendAssetResponse) => {
        // Deep-clone input to detect mutation
        const rawSnapshot = JSON.parse(JSON.stringify(raw));

        const result1 = transformApiAsset(raw);
        const result2 = transformApiAsset(raw);

        // Idempotent output (Req 1.6)
        expect(result1).toEqual(result2);

        // Input not mutated (Req 1.7)
        expect(raw).toEqual(rawSnapshot);
      }),
      { numRuns: 200 }
    );
  });

  it('transformAssetToCardData is pure: idempotent output and no input mutation', () => {
    fc.assert(
      fc.property(backendAssetArb, (raw: BackendAssetResponse) => {
        const asset = transformApiAsset(raw);
        const assetSnapshot = JSON.parse(JSON.stringify(asset));

        const card1 = transformAssetToCardData(asset);
        const card2 = transformAssetToCardData(asset);

        // Idempotent output (Req 1.6)
        expect(card1).toEqual(card2);

        // Input not mutated (Req 1.7)
        expect(asset).toEqual(assetSnapshot);
      }),
      { numRuns: 200 }
    );
  });
});

// Card Data Transform

describe('Card Data Transform', () => {
  /**
   * For any valid Asset (produced via transformApiAsset):
   * - transformAssetToCardData produces AssetCardData where:
   *   - id === assetId
   *   - filename === name
   *   - tags === tags ?? []
   */
  it('maps Asset to AssetCardData with correct id, filename, and tags', () => {
    fc.assert(
      fc.property(backendAssetArb, (raw: BackendAssetResponse) => {
        const asset: Asset = transformApiAsset(raw);
        const card = transformAssetToCardData(asset);

        // id === assetId (Req 1.8)
        expect(card.id).toBe(asset.assetId);

        // filename === name (Req 1.8)
        expect(card.filename).toBe(asset.name);

        // tags === tags ?? [] (Req 1.8)
        expect(card.tags).toEqual(asset.tags ?? []);

        // type is preserved
        expect(card.type).toBe(asset.type);

        // fileSize passes through formatted when a headline size exists
        if (asset.size > 0) {
          expect(card.fileSize).toBeTruthy();
        } else {
          expect(card.fileSize).toBeUndefined();
        }

        // status passes through for the StatusChip
        expect(card.status).toBe(asset.status);

        // description/owner pass through (omit-empty is the renderer's job)
        expect(card.description).toBe(asset.description ?? undefined);
        expect(card.owner?.id).toBe(asset.createdBy);

        // dateCreated and dateModified are strings
        expect(typeof card.dateCreated).toBe('string');
        expect(typeof card.dateModified).toBe('string');
      }),
      { numRuns: 200 }
    );
  });
});

// Managed media path derivation

describe('Managed media path derivation', () => {
  const keyArb = fc
    .array(fc.stringMatching(/^[a-z0-9-]{1,12}$/), { minLength: 1, maxLength: 4 })
    .map((parts) => parts.join('/'));

  const makeReps = (thumbKey: string, proxyKey: string) => [
    {
      representationId: 'rep-thumb',
      purposes: ['thumbnail_default'],
      components: [
        {
          componentId: 'c-1',
          locations: [{ locationId: 'l-1', origin: 'managed', uri: `s3://bucket/${thumbKey}` }],
        },
      ],
    },
    {
      representationId: 'rep-proxy',
      purposes: ['proxy/viewing'],
      components: [
        {
          componentId: 'c-2',
          locations: [{ locationId: 'l-2', origin: 'managed', uri: `s3://bucket/${proxyKey}` }],
        },
      ],
    },
  ];

  it('derives /media/thumb and /media/proxy paths from managed locations and preserves them onto the card', () => {
    fc.assert(
      fc.property(backendAssetArb, keyArb, keyArb, (raw, thumbKey, proxyKey) => {
        const withReps: BackendAssetResponse = {
          ...raw,
          representations: makeReps(thumbKey, proxyKey),
        };
        const asset = transformApiAsset(withReps);
        const card = transformAssetToCardData(asset);

        expect(asset.thumbnailUrl).toBe(`/media/thumb/${thumbKey}`);
        expect(asset.url).toBe(`/media/proxy/${proxyKey}`);
        // The card transform must NOT drop them (the pre-redesign bug).
        expect(card.thumbnail).toBe(asset.thumbnailUrl);
        expect(card.mediaUrl).toBe(asset.url);
      }),
      { numRuns: 100 }
    );
  });

  it('non-managed (connector) locations never produce /media paths', () => {
    fc.assert(
      fc.property(backendAssetArb, keyArb, (raw, key) => {
        const withReps: BackendAssetResponse = {
          ...raw,
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['thumbnail_default', 'proxy/viewing'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    { locationId: 'l-1', origin: 'connector', uri: `s3://customer/${key}` },
                  ],
                },
              ],
            },
          ],
        };
        const asset = transformApiAsset(withReps);
        expect(asset.thumbnailUrl).toBeUndefined();
        expect(asset.url).toBeUndefined();
      }),
      { numRuns: 100 }
    );
  });
});
