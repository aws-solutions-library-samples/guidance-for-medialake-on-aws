/**
 * The search page size, and the migration that makes changing it observable.
 *
 * WHY THE MIGRATION IS THE INTERESTING PART
 * `pageSize` is a PERSISTED zustand slice, and persist rehydrates the stored value
 * over the initial state. So raising `DEFAULT_PAGE_SIZE` on its own changes nothing
 * for anyone who has ever run a search — their browser still holds the old number.
 * The change would look correct in a fresh incognito window and be invisible for
 * every real user, which is the worst shape a fix can have: it reviews as done.
 *
 * These tests pin the `merge` that discards the stale value, and the reason
 * discarding is safe (no UI can set it, so a stored number is a past default rather
 * than a preference).
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_PAGE_SIZE } from '../constants';

/**
 * Reach the store as a browser would: constructed AFTER storage was seeded.
 *
 * `vi.resetModules()` is load-bearing. Persist reads storage once, at store creation,
 * and vitest caches modules per file — so without the reset every test after the first
 * would share one store built against whatever storage held at that moment, and a
 * migration assertion would silently be testing the previous test's state.
 */
async function freshStoreModule() {
  vi.resetModules();
  return await import('../store/searchStore');
}

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
});

describe('the requested page size', () => {
  it('asks for 50 rows', () => {
    // The first screenful is what a reader judges a search on. A merged result set
    // routinely reports far more moments than a short page shows, so 24 read as
    // "found little" rather than "page ended".
    expect(DEFAULT_PAGE_SIZE).toBe(50);
  });

  it('stays within the server bound', () => {
    // `_MAX_PAGE_SIZE` in backend/src/search/api/routes/content_search.py. Above it the
    // request is REJECTED as a validation error, not clamped — so an over-large value
    // here would break search outright rather than degrade it.
    expect(DEFAULT_PAGE_SIZE).toBeLessThanOrEqual(100);
    expect(DEFAULT_PAGE_SIZE).toBeGreaterThanOrEqual(1);
  });
});

describe('a legacy persisted page size is discarded, not inherited', () => {
  it('ignores a stored pageSize and uses the code default', async () => {
    // Exactly the state a returning user's browser is in: the old default, written
    // before this store carried a version at all.
    //
    // This is the assertion that matters. `pageSize` was persisted, and zustand's
    // default merge spreads the stored object over the initial state — so raising
    // DEFAULT_PAGE_SIZE alone left every returning user on 24 while looking correct
    // in a fresh incognito window.
    localStorage.setItem(
      'search-store',
      JSON.stringify({ state: { pageSize: 24, profileId: null } })
    );

    const { useSearchPageSize } = await freshStoreModule();
    // Read through the public selector; the raw store is deliberately not exported.
    const { renderHook } = await import('@testing-library/react');
    const { result } = renderHook(() => useSearchPageSize());

    expect(result.current).toBe(DEFAULT_PAGE_SIZE);
  });

  it('does the same for a VERSIONED legacy blob', async () => {
    // `migrate` cannot cover the unversioned case (zustand 5 only calls it when the
    // stored version is a number), so the correction lives in `merge` — which means it
    // must hold regardless of whether a version is present.
    localStorage.setItem(
      'search-store',
      JSON.stringify({ version: 0, state: { pageSize: 24, profileId: null } })
    );

    const { useSearchPageSize } = await freshStoreModule();
    const { renderHook } = await import('@testing-library/react');
    const { result } = renderHook(() => useSearchPageSize());

    expect(result.current).toBe(DEFAULT_PAGE_SIZE);
  });

  it('keeps a persisted profile id', async () => {
    // Dropping page size must not become collateral damage to the user's chosen lens,
    // which IS a real preference with real UI behind it.
    localStorage.setItem(
      'search-store',
      JSON.stringify({ state: { pageSize: 24, profileId: 'profile-abc' } })
    );

    // `getSelectedProfileId` is the non-hook reader the store exposes for callers
    // outside React; there is no profile selector hook.
    const { getSelectedProfileId } = await freshStoreModule();

    expect(getSelectedProfileId()).toBe('profile-abc');
  });
});
