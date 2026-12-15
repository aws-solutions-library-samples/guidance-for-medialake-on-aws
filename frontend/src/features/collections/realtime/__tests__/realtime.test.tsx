import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

vi.mock('@/features/auth', () => ({
  useAuthUser: () => ({ tenantId: 't-1', id: 'u-1' }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { collectionKeys } from '../../api/keys';
import {
  applyCollectionFrame,
  collectionChannel,
  keysForMessage,
  useCollectionLive,
} from '../useCollectionLive';
import {
  COLLECTIONS_REFRESH_DEBOUNCE_MS,
  collectionsTenantChannel,
  useCollectionsTenantLive,
} from '../useCollectionsTenantLive';

function emit(frame: Record<string, unknown>): void {
  window.dispatchEvent(new CustomEvent('theme-ws-message', { detail: frame }));
}

function setup() {
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, 'invalidateQueries').mockResolvedValue();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, invalidate, wrapper };
}

const invalidatedKeys = (spy: { mock: { calls: unknown[][] } }) =>
  spy.mock.calls.map(([filters]) => (filters as { queryKey: unknown[] }).queryKey);

describe('channel names', () => {
  it('uses the per-collection and tenant channels', () => {
    expect(collectionChannel('c-1')).toBe('collections:collection:c-1');
    expect(collectionsTenantChannel('t-1')).toBe('collections:tenant:t-1');
  });
});

describe('keysForMessage', () => {
  it('membership change refreshes items, the collection row, grants, children and by-item lookups', () => {
    const keys = keysForMessage('collections.membership_changed', 'c-1');
    expect(keys).toEqual([
      collectionKeys.items('c-1'),
      collectionKeys.detail('c-1'),
      collectionKeys.grants('c-1'),
      collectionKeys.children('c-1'),
      collectionKeys.allByItem(),
    ]);
  });

  it('order change refreshes the item pages only', () => {
    expect(keysForMessage('collections.order_changed', 'c-1')).toEqual([
      collectionKeys.items('c-1'),
    ]);
  });

  it('rule state change refreshes rules, items and the collection row', () => {
    expect(keysForMessage('collections.rule_state_changed', 'c-1')).toEqual([
      collectionKeys.rules('c-1'),
      collectionKeys.items('c-1'),
      collectionKeys.detail('c-1'),
    ]);
  });
});

describe('applyCollectionFrame', () => {
  it('invalidates the keys of a known message type', () => {
    const { client, invalidate } = setup();
    applyCollectionFrame(client, 'c-1', { type: 'collections.order_changed' });
    expect(invalidatedKeys(invalidate)).toEqual([collectionKeys.items('c-1')]);
  });

  it('ignores a type it does not know', () => {
    const { client, invalidate } = setup();
    applyCollectionFrame(client, 'c-1', { type: 'comment.created' });
    applyCollectionFrame(client, 'c-1', {});
    expect(invalidate).not.toHaveBeenCalled();
  });

  it('never refreshes this collection for a frame about another one', () => {
    const { client, invalidate } = setup();
    applyCollectionFrame(client, 'c-1', {
      type: 'collections.membership_changed',
      collectionId: 'c-2',
    });
    expect(invalidate).not.toHaveBeenCalled();
  });
});

describe('useCollectionLive', () => {
  it('invalidates on each message type delivered on its channel', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionLive('c-1'), { wrapper });

    act(() =>
      emit({ type: 'collections.rule_state_changed', channel: 'collections:collection:c-1' })
    );

    expect(invalidatedKeys(invalidate)).toContainEqual(collectionKeys.rules('c-1'));
  });

  it('ignores frames stamped for another collection channel', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionLive('c-1'), { wrapper });

    act(() => emit({ type: 'collections.order_changed', channel: 'collections:collection:c-2' }));

    expect(invalidate).not.toHaveBeenCalled();
  });

  it('stays idle without a collection id', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionLive(undefined), { wrapper });
    act(() => emit({ type: 'collections.order_changed' }));
    // No channel is open, so nothing is delivered to the hook.
    expect(invalidate).not.toHaveBeenCalled();
  });

  it('subscribes the per-collection channel', () => {
    const { wrapper } = setup();
    const sent: unknown[] = [];
    const listener = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', listener);
    renderHook(() => useCollectionLive('c-7'), { wrapper });
    window.removeEventListener('realtime-ws-send', listener);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'collections:collection:c-7' });
  });

  it('refetches the collection scope when the socket reconnects', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionLive('c-1'), { wrapper });
    act(() => {
      window.dispatchEvent(new Event('realtime-ws-open'));
    });
    expect(invalidatedKeys(invalidate)).toContainEqual(collectionKeys.scope('c-1'));
  });
});

describe('useCollectionsTenantLive', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('subscribes the tenant channel', () => {
    const { wrapper } = setup();
    const sent: unknown[] = [];
    const listener = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', listener);
    renderHook(() => useCollectionsTenantLive(), { wrapper });
    window.removeEventListener('realtime-ws-send', listener);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'collections:tenant:t-1' });
  });

  it('a refresh hint invalidates every list view, once, after the debounce', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionsTenantLive(), { wrapper });

    act(() => {
      emit({ type: 'collections.refresh', channel: 'collections:tenant:t-1' });
      emit({ type: 'collections.refresh', channel: 'collections:tenant:t-1' });
      emit({ type: 'collections.refresh', channel: 'collections:tenant:t-1' });
    });
    expect(invalidate).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(COLLECTIONS_REFRESH_DEBOUNCE_MS + 10);
    });

    const keys = invalidatedKeys(invalidate);
    expect(keys).toContainEqual(collectionKeys.lists());
    expect(keys).toContainEqual(collectionKeys.allChildren());
    expect(keys).toContainEqual(collectionKeys.favorites());
    expect(keys).toContainEqual(collectionKeys.orphaned());
    // One burst, one refresh.
    expect(
      keys.filter((k: unknown) => JSON.stringify(k) === JSON.stringify(collectionKeys.lists()))
    ).toHaveLength(1);
  });

  it('never invalidates a single collection from the hint, which names none', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionsTenantLive(), { wrapper });
    act(() => {
      emit({ type: 'collections.refresh', channel: 'collections:tenant:t-1' });
      vi.advanceTimersByTime(COLLECTIONS_REFRESH_DEBOUNCE_MS + 10);
    });
    expect(invalidatedKeys(invalidate)).not.toContainEqual(collectionKeys.detail('c-1'));
  });

  it('ignores hints for another tenant channel', () => {
    const { invalidate, wrapper } = setup();
    renderHook(() => useCollectionsTenantLive(), { wrapper });
    act(() => {
      emit({ type: 'collections.refresh', channel: 'collections:tenant:t-2' });
      vi.advanceTimersByTime(COLLECTIONS_REFRESH_DEBOUNCE_MS + 10);
    });
    expect(invalidate).not.toHaveBeenCalled();
  });
});
