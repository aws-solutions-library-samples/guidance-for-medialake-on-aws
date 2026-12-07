/**
 * Card Preferences Store — v0/v1 → v2 migration.
 *
 * Validates:
 * 1. The exact captured v0 payload migrates to the expected v1 shape
 * 2. TOTALITY: migrate(anything, 0) never throws and always yields a valid v1
 *    state (fast-check) — a throwing migrate bricks the persisted store
 * 3. migrate(v1Payload, 1) is identity (modulo sanitization)
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { migrateCardPreferences } from '../cardPreferencesStore';
import {
  DEFAULT_VISIBLE_ASSET_FIELDS,
  DEFAULT_COLLECTION_FIELD_ORDER,
  DEFAULT_ASSET_FIELD_ORDER,
  isMetadataFieldId,
} from '@/shared/components/cards/fields/registry';

// 1. Real captured v0 payload (localStorage 'card-preferences'.state, pre-v1)

const CAPTURED_V0_PAYLOAD = {
  viewMode: 'grid',
  cardSize: 'medium',
  aspectRatio: 'square',
  thumbnailScale: 'fit',
  sortField: 'name',
  sortDirection: 'asc',
  groupBy: 'none',
  showMetadata: true,
  visibleFields: {
    filename: true,
    fileType: true,
    fileSize: true,
    dimensions: true,
    duration: false,
    dateCreated: true,
    dateModified: false,
    tags: true,
    description: false,
    owner: false,
  },
  entityFields: { visibleFieldsByType: {}, showEntityMetadata: true },
};

describe('cardPreferences v0/v1 → v2 migration', () => {
  it('migrates the captured v0 default payload exactly', () => {
    const v1 = migrateCardPreferences(CAPTURED_V0_PAYLOAD, 0);
    expect(v1).toEqual({
      viewMode: 'grid',
      cardSize: 'medium',
      aspectRatio: 'square',
      thumbnailScale: 'fit',
      sortField: 'name',
      sortDirection: 'asc',
      groupBy: 'none',
      showMetadata: true,
      hideEmptyMetadataFields: false,
      assetFields: ['filename', 'fileType', 'fileSize', 'dimensions', 'dateCreated', 'tags'],
      collectionFields: [...DEFAULT_COLLECTION_FIELD_ORDER],
      entityFields: { visibleFieldsByType: {}, showEntityMetadata: true },
    });
  });

  it('keeps every field visible when the v0 record enabled everything', () => {
    const v1 = migrateCardPreferences(
      {
        ...CAPTURED_V0_PAYLOAD,
        visibleFields: Object.fromEntries(DEFAULT_ASSET_FIELD_ORDER.map((id) => [id, true])),
      },
      0
    );
    expect(v1.assetFields).toEqual(DEFAULT_ASSET_FIELD_ORDER);
  });

  it('non-default v0 preferences survive (customized settings)', () => {
    const v1 = migrateCardPreferences(
      {
        ...CAPTURED_V0_PAYLOAD,
        viewMode: 'list',
        cardSize: 'large',
        sortField: 'dateModified',
        sortDirection: 'desc',
        visibleFields: { ...CAPTURED_V0_PAYLOAD.visibleFields, owner: true, filename: false },
      },
      0
    );
    expect(v1.viewMode).toBe('list');
    expect(v1.cardSize).toBe('large');
    expect(v1.sortField).toBe('dateModified');
    expect(v1.sortDirection).toBe('desc');
    expect(v1.assetFields).not.toContain('filename');
    expect(v1.assetFields).toContain('owner');
  });

  it('a missing visibleFields record yields the full default order (v0 treated all-visible)', () => {
    const withoutFields: Record<string, unknown> = { ...CAPTURED_V0_PAYLOAD };
    delete withoutFields.visibleFields;
    const v1 = migrateCardPreferences(withoutFields, 0);
    expect(v1.assetFields).toEqual(DEFAULT_ASSET_FIELD_ORDER);
  });

  it('corrupt payloads degrade to defaults, never throw', () => {
    for (const junk of [null, undefined, 42, 'garbage', [], { viewMode: 9, visibleFields: 7 }]) {
      const v1 = migrateCardPreferences(junk, 0);
      expect(v1.viewMode).toBe('grid');
      expect(v1.assetFields.length).toBeGreaterThan(0);
      expect(v1.collectionFields).toEqual([...DEFAULT_COLLECTION_FIELD_ORDER]);
    }
  });

  it('TOTALITY: migrate(anything, 0|1|2) never throws and yields a valid v2 state', () => {
    fc.assert(
      fc.property(fc.anything(), fc.constantFrom(0, 1, 2), (persisted, version) => {
        const v1 = migrateCardPreferences(persisted, version);
        expect(['grid', 'grid-compact', 'list', 'table']).toContain(v1.viewMode);
        expect(['small', 'medium', 'large']).toContain(v1.cardSize);
        expect(['portrait', 'square', 'landscape']).toContain(v1.aspectRatio);
        expect(['fit', 'fill']).toContain(v1.thumbnailScale);
        expect(['asc', 'desc']).toContain(v1.sortDirection);
        expect(typeof v1.showMetadata).toBe('boolean');
        expect(typeof v1.hideEmptyMetadataFields).toBe('boolean');
        expect(Array.isArray(v1.assetFields)).toBe(true);
        expect(v1.assetFields.every((id) => isMetadataFieldId(id))).toBe(true);
        // No duplicates
        expect(new Set(v1.assetFields).size).toBe(v1.assetFields.length);
        expect(v1.entityFields.visibleFieldsByType).toBeTypeOf('object');
      }),
      { numRuns: 300 }
    );
  });

  it('v1 payloads migrate the new preference off without changing older settings', () => {
    const v1Payload = {
      viewMode: 'table',
      cardSize: 'small',
      aspectRatio: 'landscape',
      thumbnailScale: 'fill',
      sortField: 'size',
      sortDirection: 'desc',
      groupBy: 'type',
      showMetadata: false,
      assetFields: ['tags', 'filename'],
      collectionFields: ['name', 'owner'],
      entityFields: { visibleFieldsByType: { person: ['role'] }, showEntityMetadata: false },
    };
    expect(migrateCardPreferences(v1Payload, 1)).toEqual({
      ...v1Payload,
      hideEmptyMetadataFields: false,
    });
  });

  it('v2 preserves a valid Hide Empty Fields choice', () => {
    expect(
      migrateCardPreferences({ hideEmptyMetadataFields: true }, 2).hideEmptyMetadataFields
    ).toBe(true);
    expect(
      migrateCardPreferences({ hideEmptyMetadataFields: 'yes' }, 2).hideEmptyMetadataFields
    ).toBe(false);
  });

  it('v1 payloads with unknown field ids are sanitized (registry drift)', () => {
    const v1 = migrateCardPreferences(
      { assetFields: ['filename', 'hologram', 'tags', 'filename'] },
      1
    );
    expect(v1.assetFields).toEqual(['filename', 'tags']);
  });

  it('defaults visible fields mirror the pre-v1 defaults', () => {
    // Guard: DEFAULT_VISIBLE_ASSET_FIELDS is the migration image of v0 defaults.
    const v1 = migrateCardPreferences(CAPTURED_V0_PAYLOAD, 0);
    expect(v1.assetFields).toEqual(DEFAULT_VISIBLE_ASSET_FIELDS);
  });
});
