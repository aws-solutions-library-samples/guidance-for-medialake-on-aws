/**
 * Transform Asset Unit Tests — Edge Cases
 *
 * Concrete test fixtures (not random) for specific edge cases in
 * transformApiAsset and transformAssetToCardData.
 */

import { describe, it, expect } from 'vitest';
import {
  transformApiAsset,
  transformAssetToCardData,
  transformSearchResultToCardData,
  DEFAULT_PERMISSIONS,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import type { AssetSearchItem } from '@/features/search/types';

// Helpers

/** Minimal valid backend response — override fields per test */
function makeBackendAsset(overrides: Partial<BackendAssetResponse> = {}): BackendAssetResponse {
  return {
    assetId: 'a-001',
    tenantId: 't-001',
    inventoryId: 'inv-001',
    title: 'Test Asset',
    assetType: 'video',
    status: 'active',
    version: 1,
    fileSize: 1024,
    createdAt: '2025-01-15T10:30:00.000Z',
    updatedAt: '2025-06-20T14:45:00.000Z',
    createdBy: 'u-001',
    ...overrides,
  };
}

// transformApiAsset — edge cases

describe('transformApiAsset edge cases', () => {
  it('carries who added and last changed the asset, including the connector', () => {
    // A connector-discovered asset registers with NO user, so `createdBy` is empty
    // and `connectorId` is the only author. Dropping it here left the detail page
    // reading "Added by —" for every ingested asset.
    const raw = makeBackendAsset({ createdBy: '', updatedBy: 'u-2', connectorId: 'c-9' });
    const result = transformApiAsset(raw);
    expect(result.createdBy).toBe('');
    expect(result.updatedBy).toBe('u-2');
    expect(result.connectorId).toBe('c-9');
  });

  it('defaults size to 0 when fileSize is null', () => {
    const raw = makeBackendAsset({ fileSize: null });
    const result = transformApiAsset(raw);
    expect(result.size).toBe(0);
  });

  it('maps unrecognized assetType to "unknown"', () => {
    const raw = makeBackendAsset({ assetType: 'hologram' });
    const result = transformApiAsset(raw);
    expect(result.type).toBe('unknown');
  });

  it('converts integer version to string', () => {
    const raw = makeBackendAsset({ version: 1 });
    const result = transformApiAsset(raw);
    expect(result.version).toBe('1');
    expect(typeof result.version).toBe('string');
  });

  it('converts large version number to string', () => {
    const raw = makeBackendAsset({ version: 9999 });
    const result = transformApiAsset(raw);
    expect(result.version).toBe('9999');
  });

  it('defaults tags to empty array when undefined', () => {
    const raw = makeBackendAsset({ tags: undefined });
    const result = transformApiAsset(raw);
    expect(result.tags).toEqual([]);
  });

  it('preserves provided tags', () => {
    const raw = makeBackendAsset({ tags: ['hero', 'banner'] });
    const result = transformApiAsset(raw);
    expect(result.tags).toEqual(['hero', 'banner']);
  });

  it('defaults mimeType to application/octet-stream when classification is missing', () => {
    const raw = makeBackendAsset({ classification: undefined });
    const result = transformApiAsset(raw);
    expect(result.mimeType).toBe('application/octet-stream');
  });

  it('defaults mimeType to application/octet-stream when classification.mime_type is undefined', () => {
    const raw = makeBackendAsset({ classification: { mime_type: undefined } });
    const result = transformApiAsset(raw);
    expect(result.mimeType).toBe('application/octet-stream');
  });

  it('uses classification.mime_type when present', () => {
    const raw = makeBackendAsset({ classification: { mime_type: 'video/mp4' } });
    const result = transformApiAsset(raw);
    expect(result.mimeType).toBe('video/mp4');
  });

  it('applies default read-only permissions', () => {
    const result = transformApiAsset(makeBackendAsset());
    expect(result.permissions).toEqual(DEFAULT_PERMISSIONS);
  });

  it('normalises assetType case-insensitively', () => {
    const raw = makeBackendAsset({ assetType: 'VIDEO' });
    const result = transformApiAsset(raw);
    expect(result.type).toBe('video');
  });

  // "model" (GLB/OBJ/USD uploads) folds to '3d' — ModelRenderer draws the
  // thumbnail. "project" is deliberately NOT folded: only blender_project has
  // a proxy pipeline, so the detail player routes projects by proxy format
  // (GLB proxy → 3D viewer, none → fallback) and cards render 'project' with
  // the same thumbnail-or-icon renderer as '3d'.
  it.each([
    ['model', '3d'],
    ['project', 'project'],
  ])('maps backend assetType %s to %s so the thumbnail is rendered', (backend, expected) => {
    const result = transformApiAsset(makeBackendAsset({ assetType: backend }));
    expect(result.type).toBe(expected);
  });

  // Regression guard for the backend media-type migration (`caption` renamed
  // to `timed_text`, `data` added — schema/domain/axes.py MEDIA_TYPE_VALUES).
  // Every value the backend `MediaType` enum can emit MUST resolve to an
  // explicit frontend type: an absent map key silently becomes 'unknown' →
  // FallbackViewer, which is exactly how captions regressed to a download
  // card when the rename shipped. If the backend enum changes again, update
  // ASSET_TYPE_MAP and this table together.
  describe('backend MediaType enum coverage (assets/domain/models.py)', () => {
    it.each([
      ['video', 'video'],
      ['audio', 'audio'],
      ['image', 'image'],
      ['timed_text', 'timed_text'],
      ['document', 'document'],
      ['project', 'project'],
      ['model', '3d'],
      ['data', 'unknown'],
      ['archive', 'archive'],
      ['other', 'unknown'],
    ])('backend %s → frontend %s', (backend, expected) => {
      expect(transformApiAsset(makeBackendAsset({ assetType: backend })).type).toBe(expected);
    });

    it('accepts the legacy pre-migration `caption` spelling (S3 connector ≤ 3.0.1)', () => {
      expect(transformApiAsset(makeBackendAsset({ assetType: 'caption' })).type).toBe('timed_text');
    });
  });

  it('maps title to name', () => {
    const raw = makeBackendAsset({ title: 'My Great Video' });
    const result = transformApiAsset(raw);
    expect(result.name).toBe('My Great Video');
  });

  describe('representation versions', () => {
    it('carries currentVersionId, freshness and location object versions', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['source/original'],
              currentVersionId: 'ver-7',
              freshness: { sourceVersionId: 'ver-2' },
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-1',
                      origin: 'connector',
                      rootId: 'root-1',
                      key: 'a/b.mov',
                      objectVersionId: 'obj-v1',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      const rep = result.representations?.[0];
      expect(rep?.currentVersionId).toBe('ver-7');
      expect(rep?.freshness).toEqual({ sourceVersionId: 'ver-2' });
      expect(rep).not.toHaveProperty('version');
      expect(rep?.components?.[0].locations[0]).toMatchObject({
        rootId: 'root-1',
        key: 'a/b.mov',
        objectVersionId: 'obj-v1',
      });
    });

    it('defaults currentVersionId to null when the read carries none', () => {
      const result = transformApiAsset(
        makeBackendAsset({ representations: [{ representationId: 'rep-1', purposes: [] }] })
      );
      expect(result.representations?.[0].currentVersionId).toBeNull();
      expect(result.representations?.[0].versionSummary).toBeNull();
    });

    it('carries the version summary for the collapsed card', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: [],
              currentVersionId: 'ver-3',
              versionSummary: { currentLabel: 'v3', versionCount: 3 },
            },
          ],
        })
      );
      expect(result.representations?.[0].versionSummary).toEqual({
        currentLabel: 'v3',
        versionCount: 3,
      });
    });
  });

  describe('storage tiering facts on locations', () => {
    // The Files rail derives its tier pill from the tree. Found live: the API carried
    // tierTag=STANDARD_IA for a queued move and this mapper dropped it, so the deck
    // showed no pill after a refresh.
    it('carries accessTier, tierTag and restoreExpiry through to the location', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['source/original'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-1',
                      storageClass: 'STANDARD',
                      storageStatus: 'available',
                      tierTag: 'STANDARD_IA',
                      accessTier: 'ARCHIVE_ACCESS',
                      restoreExpiry: '2026-12-05T00:00:00Z',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      expect(result.representations?.[0].components?.[0].locations[0]).toMatchObject({
        tierTag: 'STANDARD_IA',
        accessTier: 'ARCHIVE_ACCESS',
        restoreExpiry: '2026-12-05T00:00:00Z',
      });
    });
  });

  describe('the Original location (origin external)', () => {
    // The Original is a record of where the file lives in its source system. It is kept
    // out of `locations`, which every play, download and tier path walks, so none of them
    // can be handed it; the Files list reads it from `externalLocations`.
    const withOriginal = () =>
      transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['source/original'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-copy',
                      origin: 'managed',
                      uri: 's3://derived/tenant/t/assets/a/representations/rep-1/clip.mp4',
                    },
                    {
                      locationId: 'l-original',
                      origin: 'external',
                      provider: 'made-up',
                      uri: 'made-up://bucket/clip.mp4',
                      objectVersionId: 'gen-7',
                      storageStatus: 'deleted',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );

    it('keeps it out of the locations the byte paths read', () => {
      const comp = withOriginal().representations?.[0].components?.[0];
      expect(comp?.locations.map((l) => l.locationId)).toEqual(['l-copy']);
    });

    it('keeps it, with its address, version and state, in externalLocations', () => {
      const comp = withOriginal().representations?.[0].components?.[0];
      expect(comp?.externalLocations).toHaveLength(1);
      expect(comp?.externalLocations?.[0]).toMatchObject({
        locationId: 'l-original',
        origin: 'external',
        uri: 'made-up://bucket/clip.mp4',
        objectVersionId: 'gen-7',
        storageStatus: 'deleted',
      });
    });

    it('does not derive a playable path from it', () => {
      const asset = withOriginal();
      expect(asset.url).toBeUndefined();
    });

    it('adds no externalLocations to a component without an Original', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['source/original'],
              components: [{ componentId: 'c-1', locations: [{ locationId: 'l-1' }] }],
            },
          ],
        })
      );
      expect(asset.representations?.[0].components?.[0]).not.toHaveProperty('externalLocations');
    });
  });

  // proxyFormat is what lets PlayerContainer pick a viewer on the single-read
  // fast path (embedded url, no resolve). An office document's viewing proxy is
  // a converted PDF, a PDF-source document's is a rendered webp — without the
  // format the player can't tell them apart and both drop to the fallback
  // viewer, so the detail page renders nothing for DOCX/PPTX/XLSX/PDF.
  describe('proxyFormat derivation', () => {
    it('skips a source rendition, which plays through its provider descriptor', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          assetType: 'video',
          representations: [
            {
              representationId: 'rep-rend-1',
              purposes: ['source/original', 'proxy/viewing'],
              sourceRendition: { externalId: '087bd52b', state: 'growing' },
              components: [
                {
                  componentId: 'comp-0000000a',
                  format: 'ts',
                  role: 'video.86430d89',
                  locations: [{ locationId: 'l-1', provider: 'tams', uri: 'source://x' }],
                },
              ],
            },
          ],
          sourceRenditions: {
            revision: 1,
            playingExternalId: '087bd52b',
            representationCount: 1,
            removedCount: 0,
          },
        })
      );
      expect(result.proxyFormat).toBeUndefined();
      // The rendition fields reach the Files tab.
      expect(result.representations?.[0].sourceRendition?.externalId).toBe('087bd52b');
      expect(result.representations?.[0].components?.[0].role).toBe('video.86430d89');
      expect(result.sourceRenditions?.playingExternalId).toBe('087bd52b');
    });

    it('derives the viewing-proxy format from the managed component (office → pdf)', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          assetType: 'document',
          representations: [
            {
              representationId: 'rep-proxy',
              purposes: ['proxy/viewing'],
              components: [
                {
                  componentId: 'c-1',
                  format: 'PDF',
                  locations: [
                    { locationId: 'l-1', origin: 'managed', uri: 's3://derived/t/asset/proxy.pdf' },
                  ],
                },
              ],
            },
          ],
        })
      );
      // Lower-cased so the player's format comparisons ('pdf') match.
      expect(result.proxyFormat).toBe('pdf');
      expect(result.url).toBe('/media/proxy/t/asset/proxy.pdf');
    });

    it('derives webp for a PDF-source document proxy (rendered preview)', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          assetType: 'document',
          representations: [
            {
              representationId: 'rep-proxy',
              purposes: ['proxy/viewing'],
              components: [
                {
                  componentId: 'c-1',
                  format: 'webp',
                  locations: [
                    {
                      locationId: 'l-1',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/preview.webp',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      expect(result.proxyFormat).toBe('webp');
    });

    it('prefers the component carrying the managed location url points at', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          assetType: 'document',
          representations: [
            {
              representationId: 'rep-proxy',
              purposes: ['proxy/viewing'],
              components: [
                // A connector-only component with a different format must not win
                // over the managed one, since `url` resolves to the managed bytes.
                {
                  componentId: 'c-connector',
                  format: 'docx',
                  locations: [
                    { locationId: 'l-1', origin: 'connector', uri: 's3://customer/original.docx' },
                  ],
                },
                {
                  componentId: 'c-managed',
                  format: 'pdf',
                  locations: [
                    { locationId: 'l-2', origin: 'managed', uri: 's3://derived/t/asset/proxy.pdf' },
                  ],
                },
              ],
            },
          ],
        })
      );
      expect(result.proxyFormat).toBe('pdf');
    });

    it('is undefined when there is no viewing-proxy representation', () => {
      const result = transformApiAsset(
        makeBackendAsset({
          assetType: 'document',
          representations: [
            {
              representationId: 'rep-thumb',
              purposes: ['thumbnail_default'],
              components: [
                {
                  componentId: 'c-1',
                  format: 'webp',
                  locations: [
                    {
                      locationId: 'l-1',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/thumb.webp',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      expect(result.proxyFormat).toBeUndefined();
    });
  });
});

// transformAssetToCardData — edge cases

describe('transformAssetToCardData edge cases', () => {
  describe('file size', () => {
    it('passes through the formatted headline size when present', () => {
      const asset = transformApiAsset(makeBackendAsset({ fileSize: 1024 }));
      const card = transformAssetToCardData(asset);
      // Visibility is a field preference now — the transform always provides it.
      expect(card.fileSize).toBe('1 KB');
    });

    it('is omitted when no size is known (list read without representations)', () => {
      const asset = transformApiAsset(makeBackendAsset({ fileSize: null }));
      const card = transformAssetToCardData(asset);
      expect(card.fileSize).toBeUndefined();
    });
  });

  describe('media + status passthrough (the pre-redesign transform dropped these)', () => {
    it('passes status through for the StatusChip', () => {
      const asset = transformApiAsset(makeBackendAsset({ status: 'quarantined' }));
      const card = transformAssetToCardData(asset);
      expect(card.status).toBe('quarantined');
    });

    it('passes description and owner through', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ description: 'A test asset', createdBy: 'u-042' })
      );
      const card = transformAssetToCardData(asset);
      expect(card.description).toBe('A test asset');
      expect(card.owner).toEqual({ id: 'u-042', name: 'u-042' });
    });

    it('derives thumbnail and mediaUrl from managed representation locations', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-thumb',
              purposes: ['thumbnail_default'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-1',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/thumb.webp',
                    },
                  ],
                },
              ],
            },
            {
              representationId: 'rep-proxy',
              purposes: ['proxy/viewing'],
              components: [
                {
                  componentId: 'c-2',
                  locations: [
                    { locationId: 'l-2', origin: 'managed', uri: 's3://derived/t/asset/proxy.mp4' },
                  ],
                },
              ],
            },
          ],
        })
      );
      const card = transformAssetToCardData(asset);
      expect(card.thumbnail).toBe('/media/thumb/t/asset/thumb.webp');
      expect(card.mediaUrl).toBe('/media/proxy/t/asset/proxy.mp4');
    });

    it('uses the list-read pre-derived proxyPath for mediaUrl when representations are absent', () => {
      // The LIST read carries no representations — the server pre-derives proxyPath
      // (and thumbnailPath) so the grid plays with no follow-up resolve/sign call.
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: undefined,
          thumbnailPath: '/media/thumb/t/asset/thumb.webp',
          proxyPath: '/media/proxy/t/asset/proxy.mp4',
        })
      );
      const card = transformAssetToCardData(asset);
      expect(card.thumbnail).toBe('/media/thumb/t/asset/thumb.webp');
      expect(card.mediaUrl).toBe('/media/proxy/t/asset/proxy.mp4');
    });

    it('connector-only locations yield no media paths (static icon fallback)', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-1',
              purposes: ['thumbnail_default', 'proxy/viewing'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    { locationId: 'l-1', origin: 'connector', uri: 's3://customer/file.mp4' },
                  ],
                },
              ],
            },
          ],
        })
      );
      const card = transformAssetToCardData(asset);
      expect(card.thumbnail).toBeUndefined();
      expect(card.mediaUrl).toBeUndefined();
    });

    it('derives dziPath from a tiles representation (the .dzi descriptor, not tile objects)', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-tiles',
              purposes: ['tiles'],
              components: [
                {
                  componentId: 'c-t',
                  locations: [
                    {
                      locationId: 'l-t1',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/reps/r1/v1/tiles/image_files/0/0_0.webp',
                    },
                    {
                      locationId: 'l-t2',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/reps/r1/v1/tiles/image.dzi',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      expect(asset.dziPath).toBe('/media/tiles/t/asset/reps/r1/v1/tiles/image.dzi');
    });

    it('dziPath is absent without a tiles representation', () => {
      const asset = transformApiAsset(makeBackendAsset({ representations: [] }));
      expect(asset.dziPath).toBeUndefined();
    });

    it('builds thumbnailSrcSet from ladder keys ({width}.webp), ascending', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-thumb',
              purposes: ['thumbnail_default'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-800',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/thumb/auto/800.webp',
                    },
                    {
                      locationId: 'l-400',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/thumb/auto/400.webp',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      const card = transformAssetToCardData(asset);
      expect(card.thumbnailSrcSet).toEqual([
        { url: '/media/thumb/t/asset/thumb/auto/400.webp', width: 400 },
        { url: '/media/thumb/t/asset/thumb/auto/800.webp', width: 800 },
      ]);
    });

    it('legacy single thumbnail.webp yields no srcset (renderer falls back to src)', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          representations: [
            {
              representationId: 'rep-thumb',
              purposes: ['thumbnail_default'],
              components: [
                {
                  componentId: 'c-1',
                  locations: [
                    {
                      locationId: 'l-1',
                      origin: 'managed',
                      uri: 's3://derived/t/asset/thumbnail.webp',
                    },
                  ],
                },
              ],
            },
          ],
        })
      );
      const card = transformAssetToCardData(asset);
      expect(card.thumbnailSrcSet).toBeUndefined();
      expect(card.thumbnail).toBe('/media/thumb/t/asset/thumbnail.webp');
    });
  });

  describe('date formatting', () => {
    it('dateCreated is locale-formatted from createdAt (not raw ISO)', () => {
      const asset = transformApiAsset(makeBackendAsset({ createdAt: '2025-01-15T10:30:00.000Z' }));
      const card = transformAssetToCardData(asset);
      expect(typeof card.dateCreated).toBe('string');
      // Formatted via the global locale-aware formatter — no raw ISO "T" separator.
      expect(card.dateCreated).not.toContain('T');
      expect(card.dateCreated).toContain('2025');
    });

    it('dateModified is locale-formatted from updatedAt (not raw ISO)', () => {
      const asset = transformApiAsset(makeBackendAsset({ updatedAt: '2025-06-20T14:45:00.000Z' }));
      const card = transformAssetToCardData(asset);
      expect(typeof card.dateModified).toBe('string');
      expect(card.dateModified).not.toContain('T');
      expect(card.dateModified).toContain('2025');
    });
  });

  describe('fileType derivation from mimeType', () => {
    it('video/mp4 → "Video"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'video/mp4' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('Video');
    });

    it('audio/mpeg → "Audio"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'audio/mpeg' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('Audio');
    });

    it('image/png → "Image"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'image/png' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('Image');
    });

    it('application/pdf → "PDF"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'application/pdf' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('PDF');
    });

    it('text/plain → "Text"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'text/plain' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('Text');
    });

    it('application/zip → "ZIP" (subtype fallback)', () => {
      const asset = transformApiAsset(
        makeBackendAsset({ classification: { mime_type: 'application/zip' } })
      );
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('ZIP');
    });
  });

  describe('fileType derivation from asset type when mimeType is generic', () => {
    it('falls back to the asset type label when mimeType is application/octet-stream', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          assetType: 'video',
          classification: undefined,
        })
      );
      const card = transformAssetToCardData(asset);
      // octet-stream carries no type info → the known assetType wins.
      expect(card.fileType).toBe('Video');
    });

    it('unknown asset type with generic mimeType → "File"', () => {
      const asset = transformApiAsset(
        makeBackendAsset({
          assetType: 'hologram',
          classification: undefined,
        })
      );
      // assetType unmapped → 'unknown', octet-stream ignored → "File"
      const card = transformAssetToCardData(asset);
      expect(card.fileType).toBe('File');
    });
  });

  describe('card identity and tags', () => {
    it('id equals assetId', () => {
      const asset = transformApiAsset(makeBackendAsset({ assetId: 'a-unique-id' }));
      const card = transformAssetToCardData(asset);
      expect(card.id).toBe('a-unique-id');
    });

    it('filename equals name (from title)', () => {
      const asset = transformApiAsset(makeBackendAsset({ title: 'My Document.pdf' }));
      const card = transformAssetToCardData(asset);
      expect(card.filename).toBe('My Document.pdf');
    });

    it('tags default to empty array when asset has no tags', () => {
      const asset = transformApiAsset(makeBackendAsset({ tags: undefined }));
      const card = transformAssetToCardData(asset);
      expect(card.tags).toEqual([]);
    });

    it('tags are passed through from asset', () => {
      const asset = transformApiAsset(makeBackendAsset({ tags: ['promo', 'q4'] }));
      const card = transformAssetToCardData(asset);
      expect(card.tags).toEqual(['promo', 'q4']);
    });
  });
});

// transformApiAsset — representations (per-representation size)

describe('transformApiAsset representations', () => {
  it('captures representations with their per-representation size', () => {
    const asset = transformApiAsset(
      makeBackendAsset({
        representations: [
          { representationId: 'rep-1', purposes: ['source/original'], sizeBytes: 4993598 },
        ],
      })
    );
    // The full rep subtree rides along with safe defaults.
    expect(asset.representations).toEqual([
      expect.objectContaining({
        representationId: 'rep-1',
        purposes: ['source/original'],
        sizeBytes: 4993598,
        components: [],
        originalSource: null,
      }),
    ]);
  });

  it('defaults representations to an empty array when the API omits them (list view)', () => {
    const asset = transformApiAsset(makeBackendAsset({ representations: undefined }));
    expect(asset.representations).toEqual([]);
  });

  it('derives asset.size from the source_original representation when fileSize is absent', () => {
    const asset = transformApiAsset(
      makeBackendAsset({
        fileSize: null,
        representations: [
          { representationId: 'rep-proxy', purposes: ['proxy/viewing'], sizeBytes: 100 },
          { representationId: 'rep-src', purposes: ['source/original'], sizeBytes: 4993598 },
        ],
      })
    );
    expect(asset.size).toBe(4993598);
  });
});

// transformSearchResultToCardData — replaces the inline toCardData in search.tsx

describe('transformSearchResultToCardData', () => {
  function makeSearchResult(overrides: Partial<AssetSearchItem> = {}): AssetSearchItem {
    return {
      documentKind: 'asset',
      assetId: 'a-001',
      // The pagination identity, deliberately DIFFERENT from the asset id: the card must
      // key on `assetId`, or selection/favorites/the asset bin all stop matching.
      docId: 't-001:a-001',
      title: 'Test Asset',
      assetType: 'video',
      status: 'active',
      tags: ['hero'],
      collections: [],
      projects: [],
      purposes: ['source/original', 'thumbnail'],
      thumbnailPath: '/media/thumb/t-001/a-001/thumb.webp',
      createdAt: '2025-01-15T10:30:00.000Z',
      updatedAt: '2025-06-20T14:45:00.000Z',
      createdBy: 'u-001',
      ...overrides,
    };
  }

  it('matches the old inline mapping for identity, type, thumbnail and tags', () => {
    const card = transformSearchResultToCardData(makeSearchResult());
    // The ASSET id, not the document id. `docId` is the search cursor's tiebreak; every
    // other subsystem (selection, favorites, asset bin, live status) keys on `assetId`.
    expect(card.id).toBe('a-001');
    expect(card.filename).toBe('Test Asset');
    expect(card.fileType).toBe('Video');
    expect(card.type).toBe('video');
    expect(card.thumbnail).toBe('/media/thumb/t-001/a-001/thumb.webp');
    expect(card.tags).toEqual(['hero']);
  });

  it('falls back to the id when the name is empty (old inline behavior)', () => {
    const card = transformSearchResultToCardData(makeSearchResult({ title: '' }));
    expect(card.filename).toBe('a-001');
  });

  it('carries the search proxyPath as mediaUrl so the card plays with no resolve call', () => {
    const card = transformSearchResultToCardData(
      makeSearchResult({ proxyPath: '/media/proxy/t-001/a-001/proxy.mp4' })
    );
    expect(card.mediaUrl).toBe('/media/proxy/t-001/a-001/proxy.mp4');
  });

  it('leaves mediaUrl undefined when the search hit has no proxyPath', () => {
    const card = transformSearchResultToCardData(makeSearchResult({ proxyPath: undefined }));
    expect(card.mediaUrl).toBeUndefined();
  });

  it('maps caption/timed_text to a timed_text card and unknown media types to "unknown"', () => {
    // `timed_text` is the current backend spelling; `caption` survives in
    // pre-migration search documents and maps through the same alias.
    expect(
      transformSearchResultToCardData(makeSearchResult({ assetType: 'timed_text' })).type
    ).toBe('timed_text');
    expect(transformSearchResultToCardData(makeSearchResult({ assetType: 'caption' })).type).toBe(
      'timed_text'
    );
    expect(transformSearchResultToCardData(makeSearchResult({ assetType: 'weird' })).type).toBe(
      'unknown'
    );
    expect(transformSearchResultToCardData(makeSearchResult({ assetType: undefined })).type).toBe(
      'unknown'
    );
    expect(
      transformSearchResultToCardData(makeSearchResult({ assetType: undefined })).fileType
    ).toBe('File');
  });

  it('formats dates for display (the old inline mapping leaked raw ISO strings)', () => {
    const card = transformSearchResultToCardData(makeSearchResult());
    expect(card.dateCreated).not.toContain('T');
    expect(card.dateCreated).toContain('2025');
    // Absent dates stay empty strings, as before.
    const noDates = transformSearchResultToCardData(
      makeSearchResult({ createdAt: undefined, updatedAt: undefined })
    );
    expect(noDates.dateCreated).toBe('');
    expect(noDates.dateModified).toBe('');
  });

  it('passes through a valid status and drops unknown status strings', () => {
    expect(
      transformSearchResultToCardData(makeSearchResult({ status: 'quarantined' })).status
    ).toBe('quarantined');
    expect(
      transformSearchResultToCardData(makeSearchResult({ status: 'mystery' })).status
    ).toBeUndefined();
    expect(
      transformSearchResultToCardData(makeSearchResult({ status: undefined })).status
    ).toBeUndefined();
  });
});
