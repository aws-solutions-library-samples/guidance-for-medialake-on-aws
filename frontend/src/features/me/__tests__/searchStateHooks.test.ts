/**
 * Search state hooks — the contracts that would fail silently (plan C.8).
 *
 * These are source-level assertions rather than rendered-hook tests because the
 * failure modes here are about WHICH endpoint is called and WHETHER the envelope
 * is unwrapped — both of which produce a resolving promise and a blank UI when
 * wrong, with no error anywhere.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HOOKS = fs.readFileSync(path.resolve(HERE, '../api/searchStateHooks.ts'), 'utf-8');
const CARD = fs.readFileSync(path.resolve(HERE, '../components/SearchHistoryCard.tsx'), 'utf-8');
const SEARCH_HOOKS = fs.readFileSync(path.resolve(HERE, '../../search/hooks/index.ts'), 'utf-8');

describe('search state hooks', () => {
  it('targets the me service, not the search service', () => {
    // Search state is per-user data owned by Me; the search service owns the
    // query path and has no user partition.
    // Search preferences were removed (nothing used them).
    expect(HOOKS).not.toContain('me/search/preferences');
    expect(HOOKS).toContain('me/search/history');
    expect(HOOKS).toContain('me/saved-searches');
    expect(HOOKS).not.toMatch(/['"`]search\/(history|preferences)/);
  });

  it('unwraps the response envelope on every read', () => {
    // The API returns { data, meta }; forgetting `.data` yields undefined fields
    // with a 200 and no error.
    // `[\s\S]` because prettier wraps long calls across lines.
    const reads = HOOKS.match(/await api\.(get|post|put)<[\s\S]*?\);/g) ?? [];
    expect(reads.length).toBeGreaterThan(0);
    expect(HOOKS).toMatch(/return response\.data;/);
    // The list reads go one level deeper into the paginated envelope.
    expect(HOOKS).toMatch(/return response\.data\.items;/);
  });

  it('never surfaces a failed history write as an error', () => {
    // Recording history is incidental to a search that already succeeded — a
    // failure must not toast or throw.
    const recordBlock = HOOKS.slice(
      HOOKS.indexOf('export function useRecordSearchHistory'),
      HOOKS.indexOf('export function useDeleteSearchHistoryEntry')
    );
    expect(recordBlock).toContain('logger.info');
    expect(recordBlock).not.toContain('logger.error');
    expect(recordBlock).not.toContain('toast');
  });

  it('invalidates history after a delete or clear so the list reflects it', () => {
    const deleteBlock = HOOKS.slice(
      HOOKS.indexOf('export function useDeleteSearchHistoryEntry'),
      HOOKS.indexOf('// ====', HOOKS.indexOf('useClearSearchHistory'))
    );
    expect(deleteBlock).toContain('invalidateQueries');
  });
});

describe('SearchHistoryCard', () => {
  it('formats timestamps client-side rather than trusting a server string', () => {
    // The server sends ISO-8601 UTC; the viewer's locale and timezone are applied
    // here so the same row reads correctly for every user.
    expect(CARD).toContain('formatDateTime');
  });

  it('carries the profile id AND the filters into the re-run link', () => {
    // Re-running a history entry under a different profile, or without the filters it
    // was saved with, silently returns different results. Both used to be dropped: the
    // link was built as `?q=…&profileId=…`, which lost `filters` entirely and named a
    // `profileId` the route schema did not accept, so the router stripped that too.
    //
    // The card now delegates to the shared address builder, so a history row and a saved
    // search cannot disagree about what "open this again" means. The behaviour is asserted
    // in `features/search/__tests__/url-state.test.ts`; this only pins the delegation, so
    // the card cannot quietly go back to hand-rolling a URL.
    expect(CARD).toContain('buildSearchHref');
    expect(CARD).toContain('profileId');
    expect(CARD).toContain('filters');
    expect(CARD).not.toContain('URLSearchParams');
  });

  it('confirms before clearing history', () => {
    // Clearing is irreversible.
    expect(CARD).toContain('confirmClear');
    expect(CARD).toContain('search-history-clear-confirm');
  });

  it('renders an explicit empty state instead of nothing', () => {
    expect(CARD).toContain('search-history-empty');
    expect(CARD).toContain('saved-searches-empty');
  });

  it('uses i18n for every visible string', () => {
    // No bare English literals in JSX text positions.
    expect(CARD).toContain("useI18n('search')");
    expect(CARD).toMatch(/t\('RECENT\.TITLE'\)/);
    expect(CARD).toMatch(/t\('SAVED\.TITLE'\)/);
  });
});

describe('search page history recording', () => {
  it('records only settled searches, so the count is real', () => {
    // Recording while loading would store resultCount: 0 for every search.
    expect(SEARCH_HOOKS).toContain('query.isLoading');
    // `matchedDocuments`, not a blended total: the response deliberately carries no
    // single total, so history records the count of matched documents (assets AND
    // moments) rather than inventing a figure the API never returned.
    expect(SEARCH_HOOKS).toContain('resultCount: matchedDocuments');
    expect(SEARCH_HOOKS).not.toContain('resultCount: total');
  });

  it('does not record an empty query', () => {
    // An empty query is a browse; recording it would fill history with blanks
    // on every page load.
    expect(SEARCH_HOOKS).toContain('if (!trimmedQuery');
  });

  it('deduplicates by query+filters so paging does not append duplicates', () => {
    expect(SEARCH_HOOKS).toContain('lastRecorded');
    expect(SEARCH_HOOKS).toContain('signature');
  });
});
