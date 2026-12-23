import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args) },
}));

import i18n from '@/i18n/i18n';
import {
  useNamespaceCatalog,
  useNamespaceFieldDisplay,
  useNamespaceFieldNames,
  useNamespaceFieldTexts,
  useNamespaceFormats,
} from '../namespace-catalog';

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

const block = (n: number, presentation?: Record<string, unknown> | null) => ({
  blockId: `blk-${n}`,
  namespace: `ns.n${n}`,
  displayName: `Block ${n}`,
  latestMajor: 1,
  presentation,
});

describe('useNamespaceCatalog display settings', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it('carries the display list with its jobs and the unnamed keys of each block (camelCase)', async () => {
    get.mockResolvedValue({
      data: {
        items: [
          block(1, {
            fieldDisplay: [
              { name: 'c', show: 'card', job: 'title' },
              { name: 'b', show: 'hidden', job: 'confidence' },
            ],
            unnamedKeys: 'hidden',
          }),
          block(2),
        ],
        pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
      },
    });
    const { result } = renderHook(() => useNamespaceCatalog(), { wrapper });
    await waitFor(() => expect(result.current.byNamespace.size).toBe(2));
    const one = result.current.byNamespace.get('ns.n1');
    expect(one?.fieldDisplay).toEqual([
      { name: 'c', show: 'card', job: 'title' },
      { name: 'b', show: 'hidden', job: 'confidence' },
    ]);
    expect(one?.unnamedKeys).toBe('hidden');
  });

  it('reads the record’s snake_case spelling as well', async () => {
    get.mockResolvedValue({
      data: {
        items: [
          block(1, {
            field_display: [{ name: 'b', show: 'more' }, { name: 'a' }],
            unnamed_keys: 'hidden',
          }),
        ],
        pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
      },
    });
    const { result } = renderHook(() => useNamespaceCatalog(), { wrapper });
    await waitFor(() => expect(result.current.byNamespace.size).toBe(1));
    const one = result.current.byNamespace.get('ns.n1');
    expect(one?.fieldDisplay).toEqual([
      { name: 'b', show: 'more' },
      { name: 'a', show: 'card' },
    ]);
    expect(one?.unnamedKeys).toBe('hidden');
  });

  it('reads a missing or null key as the default', async () => {
    get.mockResolvedValue({
      data: {
        items: [block(1), block(2, { field_display: null, unnamed_keys: null })],
        pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
      },
    });
    const { result } = renderHook(() => useNamespaceCatalog(), { wrapper });
    await waitFor(() => expect(result.current.byNamespace.size).toBe(2));
    for (const ns of ['ns.n1', 'ns.n2']) {
      const entry = result.current.byNamespace.get(ns);
      expect(entry?.fieldDisplay).toEqual([]);
      expect(entry?.unnamedKeys).toBe('more');
    }
  });

  it('reads a second page when the first says there is more', async () => {
    get.mockImplementation(async (url: string) =>
      url.includes('cursor=next-1')
        ? {
            data: {
              items: [block(101)],
              pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
            },
          }
        : {
            data: {
              items: [block(1)],
              pagination: { hasMore: true, nextCursor: 'next-1', pageSize: 100 },
            },
          }
    );
    const { result } = renderHook(() => useNamespaceCatalog(), { wrapper });
    await waitFor(() => expect(result.current.byNamespace.size).toBe(2));
    expect(get).toHaveBeenCalledTimes(2);
    expect(get.mock.calls[1][0]).toContain('cursor=next-1');
  });

  it('resolves all 130 blocks across two pages', async () => {
    const all = Array.from({ length: 130 }, (_, i) =>
      block(i + 1, { fieldDisplay: [{ name: 'x', show: 'hidden' }] })
    );
    get.mockImplementation(async (url: string) =>
      url.includes('cursor=p2')
        ? {
            data: {
              items: all.slice(100),
              pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
            },
          }
        : {
            data: {
              items: all.slice(0, 100),
              pagination: { hasMore: true, nextCursor: 'p2', pageSize: 100 },
            },
          }
    );
    const { result } = renderHook(() => useNamespaceCatalog(), { wrapper });
    await waitFor(() => expect(result.current.byNamespace.size).toBe(130));
    expect(result.current.byNamespace.get('ns.n130')?.fieldDisplay).toEqual([
      { name: 'x', show: 'hidden' },
    ]);
  });
});

describe('useNamespaceFieldNames', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it("returns the version's wire names in its own order", async () => {
    get.mockResolvedValue({
      data: {
        fields: [
          { fieldId: 'f1', name: 'second' },
          { fieldId: 'f2', name: 'first' },
        ],
        fieldSnapshot: [
          { fieldId: 'f1', displayName: 'Second', type: 'enum' },
          { fieldId: 'f2', displayName: 'First', type: 'string' },
        ],
      },
    });
    const entry = {
      namespace: 'ns.x',
      displayName: 'x',
      blockId: 'blk-1',
      latestMajor: 1,
    };
    const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
    await waitFor(() => expect(result.current.versionNames).toEqual(['second', 'first']));
    expect(result.current.labels.get('second')?.displayName).toBe('Second');
  });

  it("returns each field's catalog type by its wire name", async () => {
    get.mockResolvedValue({
      data: {
        fields: [
          { fieldId: 'f1', name: 'kind' },
          { fieldId: 'f2', name: 'note' },
          { fieldId: 'f3', name: 'unread' },
        ],
        fieldSnapshot: [
          { fieldId: 'f1', type: 'enum' },
          { fieldId: 'f2', type: 'string' },
        ],
      },
    });
    const entry = { namespace: 'ns.x', displayName: 'x', blockId: 'blk-1', latestMajor: 1 };
    const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
    await waitFor(() => expect(result.current.types.size).toBe(2));
    expect(result.current.types.get('kind')).toBe('enum');
    expect(result.current.types.get('note')).toBe('string');
    expect(result.current.types.has('unread')).toBe(false);
  });

  it("returns each field's catalog type and unit as its format", async () => {
    get.mockResolvedValue({
      data: {
        fields: [
          { fieldId: 'f1', name: 'weight' },
          { fieldId: 'f2', name: 'note' },
          { fieldId: 'f3', name: 'odd' },
        ],
        fieldSnapshot: [
          { fieldId: 'f1', type: 'integer', unit: 'bytes' },
          { fieldId: 'f2', type: 'string', unit: null },
          { fieldId: 'f3', type: 'number', unit: 'furlongs' },
        ],
      },
    });
    const entry = { namespace: 'ns.x', displayName: 'x', blockId: 'blk-1', latestMajor: 1 };
    const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
    await waitFor(() => expect(result.current.formats.size).toBe(3));
    expect(result.current.formats.get('weight')).toEqual({ type: 'integer', unit: 'bytes' });
    expect(result.current.formats.get('note')).toEqual({ type: 'string', unit: null });
    expect(result.current.formats.get('weight')).not.toHaveProperty('valueNames');
    // A unit outside the closed set is no unit.
    expect(result.current.formats.get('odd')).toEqual({ type: 'number', unit: null });
  });

  it('carries an enum field’s value names into its format', async () => {
    get.mockResolvedValue({
      data: {
        fields: [{ fieldId: 'f1', name: 'status' }],
        fieldSnapshot: [
          {
            fieldId: 'f1',
            type: 'enum',
            valueNames: { live: { en: 'In progress', fr: 'En cours' }, junk: 'x' },
          },
        ],
      },
    });
    const entry = { namespace: 'ns.x', displayName: 'x', blockId: 'blk-1', latestMajor: 1 };
    const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
    await waitFor(() => expect(result.current.formats.size).toBe(1));
    expect(result.current.formats.get('status')).toEqual({
      type: 'enum',
      unit: null,
      valueNames: { live: { en: 'In progress', fr: 'En cours' } },
    });
  });

  it("labels a field with its display name in the user's language, else the default", async () => {
    get.mockResolvedValue({
      data: {
        fields: [
          { fieldId: 'f1', name: 'summary' },
          { fieldId: 'f2', name: 'headline' },
        ],
        fieldSnapshot: [
          {
            fieldId: 'f1',
            type: 'text',
            displayName: 'Summary',
            displayNames: { fr: 'Résumé' },
          },
          { fieldId: 'f2', type: 'string', displayName: 'Headline', displayNames: {} },
        ],
      },
    });
    const entry = { namespace: 'ns.x', displayName: 'x', blockId: 'blk-1', latestMajor: 1 };
    await i18n.changeLanguage('fr');
    try {
      const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
      await waitFor(() => expect(result.current.labels.size).toBe(2));
      expect(result.current.labels.get('summary')?.displayName).toBe('Résumé');
      expect(result.current.labels.get('headline')?.displayName).toBe('Headline');
    } finally {
      await i18n.changeLanguage('en');
    }
    const { result } = renderHook(() => useNamespaceFieldNames(entry), { wrapper });
    await waitFor(() => expect(result.current.labels.size).toBe(2));
    expect(result.current.labels.get('summary')?.displayName).toBe('Summary');
  });
});

describe('useNamespaceFormats', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  const versionOf = (fields: Array<[string, string, string | null]>) => ({
    data: {
      fields: fields.map(([name], i) => ({ fieldId: `f${i}`, name })),
      fieldSnapshot: fields.map(([, type, unit], i) => ({ fieldId: `f${i}`, type, unit })),
    },
  });

  it('merges the formats of every block under the prefix, by field name', async () => {
    get.mockImplementation(async (url: string) => {
      if (url.includes('blk-1/versions')) {
        return versionOf([
          ['sampleRate', 'integer', 'Hz'],
          ['duration', 'number', 'seconds'],
        ]);
      }
      if (url.includes('blk-2/versions')) {
        return versionOf([
          ['width', 'integer', 'px'],
          ['duration', 'number', 'ms'],
        ]);
      }
      return {
        data: {
          items: [
            { ...block(1), namespace: 'technical.audio' },
            { ...block(2), namespace: 'technical.video' },
            { ...block(3), namespace: 'descriptive.base' },
          ],
          pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
        },
      };
    });
    const { result } = renderHook(() => useNamespaceFormats('technical.'), { wrapper });
    await waitFor(() => expect(result.current.size).toBe(3));
    expect(result.current.get('sampleRate')).toEqual({ type: 'integer', unit: 'Hz' });
    expect(result.current.get('width')).toEqual({ type: 'integer', unit: 'px' });
    // Two blocks name `duration`: the namespace that sorts first answers.
    expect(result.current.get('duration')).toEqual({ type: 'number', unit: 'seconds' });
    // A key no technical block names has no format.
    expect(result.current.has('title')).toBe(false);
  });

  it('is empty when no block carries the prefix', async () => {
    get.mockResolvedValue({
      data: { items: [], pagination: { hasMore: false, nextCursor: null, pageSize: 100 } },
    });
    const { result } = renderHook(() => useNamespaceFormats('technical.'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(result.current.size).toBe(0);
  });
});

describe('useNamespaceFieldTexts', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it('returns the formats and labels of each named namespace, and none for an unclaimed one', async () => {
    get.mockImplementation(async (url: string) =>
      url.includes('/versions/')
        ? {
            data: {
              fields: [{ fieldId: 'f1', name: 'rate' }],
              fieldSnapshot: [
                { fieldId: 'f1', type: 'number', unit: 'bps', displayName: 'Bit rate' },
              ],
            },
          }
        : {
            data: {
              items: [block(1)],
              pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
            },
          }
    );
    const namespaces = ['ns.n1', 'ns.none'];
    const { result } = renderHook(() => useNamespaceFieldTexts(namespaces), { wrapper });
    await waitFor(() => expect(result.current.size).toBe(1));
    const texts = result.current.get('ns.n1');
    expect(texts?.formats.get('rate')).toEqual({ type: 'number', unit: 'bps' });
    expect(texts?.labels.get('rate')?.displayName).toBe('Bit rate');
    expect(result.current.has('ns.none')).toBe(false);
  });
});

describe('useNamespaceFieldDisplay', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it('returns the field that holds each job', async () => {
    get.mockImplementation(async (url: string) =>
      url.includes('/versions/')
        ? {
            data: {
              fields: [
                { fieldId: 'f1', name: 'label' },
                { fieldId: 'f2', name: 'status' },
              ],
              fieldSnapshot: [
                { fieldId: 'f1', type: 'string', displayName: 'Label' },
                { fieldId: 'f2', type: 'string', displayName: 'Status' },
              ],
            },
          }
        : {
            data: {
              items: [
                block(1, {
                  field_display: [
                    { name: 'label', show: 'card', job: 'title' },
                    { name: 'status', show: 'hidden', job: 'progress' },
                  ],
                }),
              ],
              pagination: { hasMore: false, nextCursor: null, pageSize: 100 },
            },
          }
    );
    const { result } = renderHook(() => useNamespaceFieldDisplay('ns.n1'), { wrapper });
    await waitFor(() => expect(result.current.jobs.size).toBe(2));
    expect(result.current.jobs.get('title')).toBe('label');
    expect(result.current.jobs.get('progress')).toBe('status');
    await waitFor(() => expect(result.current.order).toEqual(['label', 'status']));
    expect(result.current.formats.get('label')).toEqual({ type: 'string', unit: null });
    expect(result.current.labels.get('status')?.displayName).toBe('Status');
  });

  it('holds no job for a namespace no block claims', async () => {
    get.mockResolvedValue({
      data: { items: [], pagination: { hasMore: false, nextCursor: null, pageSize: 100 } },
    });
    const { result } = renderHook(() => useNamespaceFieldDisplay('ns.none'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(result.current.jobs.size).toBe(0);
    expect(result.current.order).toEqual([]);
  });
});
