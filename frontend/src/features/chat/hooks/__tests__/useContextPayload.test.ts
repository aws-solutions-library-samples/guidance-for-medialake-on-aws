import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { ResolvedReference } from '../../mentions/types';

const warnMock = vi.fn();
vi.mock('@/utils/logger', () => ({
  logger: {
    warn: (...a: unknown[]) => warnMock(...a),
    info: vi.fn(),
    error: vi.fn(),
    debug: vi.fn(),
  },
}));

// The Asset Bin selection is empty for these tests (mention wiring is the focus).
vi.mock('@/features/asset-bin/store/assetBinStore', () => ({
  useAssetBinItems: () => [],
}));

// A minimal query client whose cache is always empty.
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ getQueryData: () => undefined }),
}));

import { useContextPayload } from '../useContextPayload';

function mention(overrides: Partial<ResolvedReference> = {}): ResolvedReference {
  return {
    type: 'person',
    key: 'name',
    value: 'Ted Calder',
    id: 'ent-123',
    displayValue: 'Ted Calder',
    ...overrides,
  };
}

describe('useContextPayload — mentionedEntities', () => {
  beforeEach(() => {
    warnMock.mockClear();
    // Deterministic route so the payload shape is stable.
    window.history.pushState({}, '', '/assets');
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('carries mentionedEntities as camelCase entries when mentions resolve', () => {
    const { result } = renderHook(() => useContextPayload());
    const payload = result.current([
      mention(),
      mention({
        type: 'asset',
        key: 'externalId',
        value: 'MAM-1',
        id: 'a-1',
        displayValue: 'Clip',
      }),
    ]);

    expect(payload.mentionedEntities).toEqual([
      {
        type: 'person',
        key: 'name',
        value: 'Ted Calder',
        id: 'ent-123',
        displayValue: 'Ted Calder',
      },
      { type: 'asset', key: 'externalId', value: 'MAM-1', id: 'a-1', displayValue: 'Clip' },
    ]);
    expect(warnMock).not.toHaveBeenCalled();
  });

  it('omits the key entirely when no mentions resolve', () => {
    const { result } = renderHook(() => useContextPayload());

    const emptyArg = result.current([]);
    expect('mentionedEntities' in emptyArg).toBe(false);

    const noArg = result.current();
    expect('mentionedEntities' in noArg).toBe(false);
  });

  it('drops mentions from the end (with a warning) when the payload exceeds the 256KB cap', () => {
    const { result } = renderHook(() => useContextPayload());

    // Each mention is ~8KB of displayValue; 40 of them (~320KB) overflow the 256KB cap.
    const big = 'x'.repeat(8 * 1024);
    const mentions = Array.from({ length: 40 }, (_, i) =>
      mention({ id: `ent-${i}`, value: `v-${i}`, displayValue: `${i}-${big}` })
    );

    const payload = result.current(mentions);

    expect(payload.mentionedEntities).toBeDefined();
    expect(payload.mentionedEntities!.length).toBeLessThan(mentions.length);
    // Kept entries are the ones from the FRONT of the array.
    expect(payload.mentionedEntities![0].id).toBe('ent-0');
    expect(JSON.stringify(payload).length).toBeLessThanOrEqual(256 * 1024);
    expect(warnMock).toHaveBeenCalledTimes(1);
    const [, ctx] = warnMock.mock.calls[0];
    expect((ctx as { droppedCount: number }).droppedCount).toBeGreaterThan(0);
  });
});
