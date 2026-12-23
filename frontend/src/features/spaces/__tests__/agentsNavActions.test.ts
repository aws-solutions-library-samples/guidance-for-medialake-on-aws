/**
 * The agent's navigation actions as tabs (`navActions.ts`): a bad asset id or a request too large
 * to store makes no tab, so the caller applies the action the usual way (retest F2, F4, N01-N05).
 */
import { describe, expect, it } from 'vitest';
import { tabRequestOfAction } from '@/spaces/agents/src/navActions';

const nav = (path: string) =>
  tabRequestOfAction({ actionId: 'x', actionType: 'navigate', payload: { target_path: path } });

describe('navigate', () => {
  it.each([
    '/assets/..',
    '/assets/%2e%2e',
    '/assets/a%2Fb',
    '/assets/a/b',
    '/assets/a%3Fb%23c',
    '/assets/..%2F..%2Fusers',
    '/assets/%E0%A4%A',
    '/assets/a%20b',
    '/assets/',
  ])('%s makes no tab', (path) => {
    expect(nav(path)).toBeNull();
  });

  it('a good asset id opens an asset tab, decoded once', () => {
    expect(nav('/assets/asset-9')).toEqual({ tool: 'get_asset', args: { asset_id: 'asset-9' } });
    expect(nav('/assets/asset%3A9')).toEqual({ tool: 'get_asset', args: { asset_id: 'asset:9' } });
  });

  it('/search with q opens a search tab; /search/x and /searchx do not (N03)', () => {
    expect(nav('/search?q=harbour')).toEqual({ tool: 'search_assets', args: { q: 'harbour' } });
    expect(nav('/search/x')).toBeNull();
    expect(nav('/searchx?q=a')).toBeNull();
  });

  it('a search text too large for a stored tab makes no tab (F4)', () => {
    expect(nav(`/search?q=${'q'.repeat(2000)}`)).toBeNull();
  });

  it('another origin makes no tab', () => {
    expect(nav('//evil.example/assets/a')).toBeNull();
  });
});

describe('apply_search_filter', () => {
  const act = (payload: Record<string, unknown>) =>
    tabRequestOfAction({ actionId: 'x', actionType: 'apply_search_filter', payload });

  it('opens a search tab for a query', () => {
    expect(act({ query: 'mayor' })).toEqual({ tool: 'search_assets', args: { q: 'mayor' } });
  });

  it('no query makes no tab (N04)', () => {
    expect(act({})).toBeNull();
    expect(act({ query: '' })).toBeNull();
  });

  it('a query too large to store makes no tab (F4)', () => {
    expect(act({ query: 'q'.repeat(2000) })).toBeNull();
    expect(act({ query: 'a\ud800' })).toBeNull();
  });
});

describe('open_drawer', () => {
  const act = (payload: Record<string, unknown>) =>
    tabRequestOfAction({ actionId: 'x', actionType: 'open_drawer', payload });

  it('opens an asset tab for a good id', () => {
    expect(act({ target: 'asset', id: 'A1' })).toEqual({
      tool: 'get_asset',
      args: { asset_id: 'A1' },
    });
  });

  it.each(['..', '../../users', 'a/b', 'a?b#c', '%2e%2e'])('id %j makes no tab', (id) => {
    expect(act({ target: 'asset', id })).toBeNull();
  });

  it('a target that is not an asset makes no tab (N05)', () => {
    expect(act({ target: 'collection', id: 'x' })).toBeNull();
  });
});
