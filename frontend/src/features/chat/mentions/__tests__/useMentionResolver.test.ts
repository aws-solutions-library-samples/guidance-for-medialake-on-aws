import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { CapabilitiesDocument } from '../types';

const getMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...args: unknown[]) => getMock(...args) },
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

import {
  useMentionResolver,
  resolveMention,
  toSuggestions,
  RESOLVER_DEBOUNCE_MS,
} from '../useMentionResolver';

const DOC: CapabilitiesDocument = {
  resolvableTypes: {
    person: {
      kind: 'entityType',
      displayField: 'fullName',
      defaultKeyPolicy: ['slug', 'name'],
      resolver: { service: 'entity', endpointTemplate: 'entities?type=person&q={value}' },
      keys: { name: { searchable: true, type: 'string' }, slug: { type: 'string' } },
    },
  },
};

describe('toSuggestions', () => {
  it('maps items using id and displayField across envelope shapes', () => {
    const payload = { data: { items: [{ id: 'p1', fullName: 'Ted Calder', name: 'ted' }] } };
    expect(toSuggestions(payload, 'fullName', 'name')).toEqual([
      { id: 'p1', value: 'ted', displayValue: 'Ted Calder' },
    ]);
  });

  it('skips items with no id', () => {
    expect(toSuggestions({ items: [{ fullName: 'x' }] }, 'fullName', 'name')).toEqual([]);
  });

  it('handles a bare array payload', () => {
    expect(toSuggestions([{ id: 'a', fullName: 'A' }], 'fullName', 'name')).toEqual([
      { id: 'a', value: 'A', displayValue: 'A' },
    ]);
  });

  it('filters a fuzzy/unfiltered payload to matched-key prefix matches', () => {
    // The resolver returns a fuzzy candidate set (free-text). Only items whose
    // matched-key (`name`) value starts with the typed fragment survive.
    const payload = {
      items: [
        { id: 'p1', fullName: 'Ted Calder', name: 'ted' },
        { id: 'p2', fullName: 'Teddy Lowell', name: 'teddy' },
        { id: 'p3', fullName: 'Jane Doe', name: 'jane' },
      ],
    };
    const suggestions = toSuggestions(payload, 'fullName', 'name', 'ted');
    expect(suggestions.map((s) => s.id)).toEqual(['p1', 'p2']);
  });

  it('falls back to displayField prefix when the matched-key field is absent', () => {
    const payload = {
      items: [
        { id: 'p1', fullName: 'Ted Calder' },
        { id: 'p2', fullName: 'Jane' },
      ],
    };
    // No `name` field on items → prefix-match against displayField (`fullName`).
    const suggestions = toSuggestions(payload, 'fullName', 'name', 'ted');
    expect(suggestions.map((s) => s.id)).toEqual(['p1']);
  });
});

describe('useMentionResolver (debounced)', () => {
  beforeEach(() => {
    getMock.mockReset();
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('debounces the resolver call and returns filtered suggestions', async () => {
    getMock.mockResolvedValue({
      data: { items: [{ id: 'p1', fullName: 'Ted Calder', name: 'ted' }] },
    });

    const { result } = renderHook(() =>
      useMentionResolver({ document: DOC, type: 'person', key: 'name', value: 'Te', enabled: true })
    );

    // Not called before the debounce elapses.
    expect(getMock).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESOLVER_DEBOUNCE_MS);
    });

    expect(getMock).toHaveBeenCalledWith('entities?type=person&q=Te');
    expect(result.current.suggestions).toHaveLength(1);
    expect(result.current.suggestions[0].displayValue).toBe('Ted Calder');
  });

  it('does not call the resolver when disabled', async () => {
    renderHook(() =>
      useMentionResolver({ document: DOC, type: 'person', key: 'slug', value: 'x', enabled: false })
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESOLVER_DEBOUNCE_MS * 2);
    });
    expect(getMock).not.toHaveBeenCalled();
  });

  it('degrades to empty suggestions on resolver failure (never throws)', async () => {
    getMock.mockRejectedValue(new Error('boom'));
    const { result } = renderHook(() =>
      useMentionResolver({ document: DOC, type: 'person', key: 'name', value: 'Te', enabled: true })
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESOLVER_DEBOUNCE_MS);
    });
    expect(result.current.isLoading).toBe(false);
    expect(result.current.suggestions).toEqual([]);
  });
});

describe('resolveMention (one-shot)', () => {
  beforeEach(() => getMock.mockReset());

  it('resolves an explicit-key mention on an exact match', async () => {
    getMock.mockResolvedValue({
      data: { items: [{ id: 'p1', fullName: 'Ted Calder', name: 'ted' }] },
    });
    const ref = await resolveMention(DOC, { type: 'person', key: 'name', value: 'Ted' });
    expect(getMock).toHaveBeenCalledWith('entities?type=person&q=Ted');
    expect(ref).toEqual({
      type: 'person',
      key: 'name',
      value: 'Ted',
      id: 'p1',
      displayValue: 'Ted Calder',
    });
  });

  it('picks the exact match out of a polluted candidate set (never first-hit)', async () => {
    // The free-text resolver returns many fuzzy candidates. Resolution must
    // commit to the EXACT matched-key match, not the first item.
    getMock.mockResolvedValue({
      data: {
        items: [
          { id: 'p0', fullName: 'Zzz First', name: 'aaa' },
          { id: 'p1', fullName: 'Ted Calder', name: 'ted' },
          { id: 'p2', fullName: 'Teddy Lowell', name: 'teddy' },
        ],
      },
    });
    const ref = await resolveMention(DOC, { type: 'person', key: 'name', value: 'Ted' });
    expect(ref?.id).toBe('p1');
  });

  it('returns null when nothing exactly matches (degrade-to-text path)', async () => {
    // A prefix hit ("tommy" starts with "ted") is NOT an exact match → null.
    getMock.mockResolvedValue({
      data: { items: [{ id: 'p2', fullName: 'Teddy Lowell', name: 'teddy' }] },
    });
    expect(await resolveMention(DOC, { type: 'person', key: 'name', value: 'Ted' })).toBeNull();
  });

  it('returns null when the resolver is empty (degrade-to-text path)', async () => {
    getMock.mockResolvedValue({ data: { items: [] } });
    expect(await resolveMention(DOC, { type: 'person', key: 'name', value: 'nobody' })).toBeNull();
  });

  it('dedupes identical candidate paths into a single fetch and attributes the matched key', async () => {
    // Key omitted → walk defaultKeyPolicy ['slug', 'name']. With `{key}` gone
    // from the template both candidates build the SAME path, so exactly one
    // HTTP call happens. `slug` is absent (and displayField `Jane Doe` != jane),
    // so the second policy key `name` is the one that exactly matches.
    getMock.mockResolvedValue({
      data: { items: [{ id: 'p2', fullName: 'Jane Doe', name: 'jane' }] },
    });
    const ref = await resolveMention(DOC, { type: 'person', value: 'jane' });
    expect(getMock).toHaveBeenCalledTimes(1);
    expect(getMock).toHaveBeenCalledWith('entities?type=person&q=jane');
    expect(ref?.id).toBe('p2');
    expect(ref?.key).toBe('name');
  });

  it('attributes the first policy key when it exactly matches its own field', async () => {
    // Here `slug` (first policy entry) exactly matches → it wins the attribution.
    getMock.mockResolvedValue({
      data: { items: [{ id: 'p3', fullName: 'Jane Doe', name: 'janed', slug: 'jane' }] },
    });
    const ref = await resolveMention(DOC, { type: 'person', value: 'jane' });
    expect(getMock).toHaveBeenCalledTimes(1);
    expect(ref?.id).toBe('p3');
    expect(ref?.key).toBe('slug');
  });
});
