import { describe, expect, it } from 'vitest';

import en from '@/i18n/locales/en/collections.json';
import fr from '@/i18n/locales/fr/collections.json';

import { fieldLabel } from '../fieldLabel';

const translator =
  (bundle: Record<string, unknown>) =>
  (key: string): string => {
    const value = key
      .split('.')
      .reduce<unknown>(
        (node, part) =>
          node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined,
        bundle
      );
    return typeof value === 'string' ? value : key;
  };

const FIELDS = ['asset_id', 'asset_type', 'created_at', 'format', 'entity_id', 'tags', 'title'];

describe('fieldLabel', () => {
  it.each([
    ['en', en],
    ['fr', fr],
  ])('never shows a raw key in %s', (_lang, bundle) => {
    const t = translator(bundle as Record<string, unknown>);
    for (const field of FIELDS) {
      const label = fieldLabel(field, t);
      expect(label).not.toMatch(/FIELD_NAME/);
      expect(label.length).toBeGreaterThan(0);
    }
  });

  it('uses the translated name', () => {
    const t = translator(en as Record<string, unknown>);
    expect(fieldLabel('asset_type', t)).toBe(
      (en as { SMART: { FIELD_NAME: Record<string, string> } }).SMART.FIELD_NAME.ASSET_TYPE
    );
  });

  it('falls back to a spelled-out name when a key is missing', () => {
    const t = (key: string) => key;
    expect(fieldLabel('asset_type', t)).toBe('Asset type');
    expect(fieldLabel('metadata.technical.video.width', t)).toBe('Metadata technical video width');
  });
});
