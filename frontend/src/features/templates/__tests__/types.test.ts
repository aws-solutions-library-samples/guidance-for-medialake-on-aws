/**
 * The wire contract the catalog surfaces read.
 *
 * The facet-axis assertions are the ones worth having: the axis name has to be
 * byte-identical in four places (query param, projection field, i18n key, this
 * union), and a rename in any one of them makes facet counts disagree with the
 * rows they count. A type alone cannot catch that, because the value crosses the
 * wire as a string.
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { toKeySegment } from '@/i18n/keySegment';

import { FACET_AXES, entryId, entryVersion, resourceTotal, type CatalogEntry } from '../types';

const here = dirname(fileURLToPath(import.meta.url));

/** `__dirname` does not exist in this frontend's ESM tests. */
function loadLocale(locale: string): Record<string, Record<string, Record<string, string>>> {
  return JSON.parse(
    readFileSync(join(here, '..', '..', '..', 'i18n', 'locales', locale, 'templates.json'), 'utf8')
  );
}

function entry(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'internal_template',
    name: 'Default Video Pipeline',
    description: '',
    category: 'video',
    tags: [],
    kind: ['pipeline'],
    origin: 'internal',
    tenantId: 'SYSTEM',
    ...over,
  };
}

describe('facet axes match the backend closed enum', () => {
  it('lists exactly the five selectable axes', () => {
    expect([...FACET_AXES]).toEqual([
      'content_type',
      'kind',
      'category',
      'tags',
      'required_integration',
    ]);
  });

  it('does not use `domain` as an axis name', () => {
    // It is retired: the catalog once said "domain", the store says "kind", and leaving
    // the split unresolved is how a count contradicts its own result set.
    expect(FACET_AXES).not.toContain('domain');
  });

  it('has an i18n label for every axis in both locales', () => {
    for (const locale of ['en', 'fr']) {
      const labels = loadLocale(locale).FACETS.AXIS;
      for (const axis of FACET_AXES) {
        expect(labels[toKeySegment(axis)], `${locale} missing label for ${axis}`).toBeTruthy();
      }
    }
  });

  it('keeps the reserved origin axis out of the selectable set', () => {
    expect(FACET_AXES).not.toContain('origin');
  });
});

describe('entry identity across doc types', () => {
  it('prefers the doc type-specific identifier', () => {
    expect(entryId(entry({ templateId: 'tpl-1' }))).toBe('tpl-1');
    expect(entryId(entry({ packageId: 'pkg-1' }))).toBe('pkg-1');
    expect(entryId(entry({ standaloneResourceId: 'res-1' }))).toBe('res-1');
  });

  it('falls back to the name rather than rendering undefined as a key', () => {
    expect(entryId(entry())).toBe('Default Video Pipeline');
  });
});

describe('EN and FR ship together', () => {
  it('has the same key set in both locales', () => {
    // A missing FR key renders the raw key string in the UI, and i18n sync
    // validation fails the build — so the two are asserted here rather than
    // discovered later.
    const flatten = (node: unknown, prefix = ''): string[] =>
      typeof node === 'object' && node !== null
        ? Object.entries(node as Record<string, unknown>).flatMap(([key, value]) =>
            flatten(value, prefix ? `${prefix}.${key}` : key)
          )
        : [prefix];

    expect(flatten(loadLocale('fr')).sort()).toEqual(flatten(loadLocale('en')).sort());
  });
});

describe('version display', () => {
  it('reads a release for external entries and a version for internal ones', () => {
    expect(entryVersion(entry({ latestReleaseVersion: '1.2.0' }))).toBe('1.2.0');
    expect(entryVersion(entry({ currentVersion: '2.0.0' }))).toBe('2.0.0');
  });

  it('returns null when neither is set, so the cell can render a dash', () => {
    expect(entryVersion(entry())).toBeNull();
  });
});

describe('resource totals', () => {
  it('sums the per-kind counts the server sent', () => {
    expect(resourceTotal(entry({ resourceCounts: { pipeline: 1, prompt: 2, schema: 7 } }))).toBe(
      10
    );
  });

  it('returns null when the field is absent, NOT zero', () => {
    // The distinction is load bearing. A package with no resources would be a
    // broken package, so reporting "0 resources" for "the server did not say"
    // invents a fault. Absent is real: the degraded listing projects base-table
    // records through a different path, and roots written before
    // `resource_counts` existed carry none.
    expect(resourceTotal(entry())).toBeNull();
    expect(resourceTotal(entry({ resourceCounts: {} }))).toBeNull();
  });

  it('ignores non-numeric values rather than producing NaN', () => {
    const counts = { pipeline: 2, prompt: undefined } as unknown as Record<string, number>;
    expect(resourceTotal(entry({ resourceCounts: counts }))).toBe(2);
  });
});
