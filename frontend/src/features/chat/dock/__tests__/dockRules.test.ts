import { describe, expect, it } from 'vitest';
import {
  cachedDisplayName,
  isDockHiddenRoute,
  isDockVisible,
  pageContextLabel,
} from '../dockRules';

describe('isDockHiddenRoute', () => {
  it.each([
    ['/chat/abc', true],
    ['/editor', true],
    ['/editor/x', true],
    ['/assets/a-1/edit', true],
    ['/review/r-1', true],
    ['/', false],
    ['/search', false],
    ['/assets', false],
    ['/assets/a-1', false],
    ['/review', false],
    ['/editorial', false],
    ['/chatter', false],
  ])('%s → %s', (path, hidden) => {
    expect(isDockHiddenRoute(path)).toBe(hidden);
  });
});

describe('isDockVisible', () => {
  const base = { pathname: '/', preference: undefined, chatOpen: false, assistantConfigured: true };

  it('shows by default on an ordinary page', () => {
    expect(isDockVisible(base)).toBe(true);
  });
  it('hides when the user turned it off', () => {
    expect(isDockVisible({ ...base, preference: false })).toBe(false);
  });
  it('hides while the chat panel is open', () => {
    expect(isDockVisible({ ...base, chatOpen: true })).toBe(false);
  });
  it('hides when the environment has no assistant', () => {
    expect(isDockVisible({ ...base, assistantConfigured: false })).toBe(false);
  });
  it('hides on full-screen tools', () => {
    expect(isDockVisible({ ...base, pathname: '/editor' })).toBe(false);
  });
});

describe('pageContextLabel', () => {
  const names: Record<string, string> = { 'asset:a-1': 'Interview.mp4' };
  const nameOf = (kind: string, id: string) => names[`${kind}:${id}`] ?? null;

  it('names a loaded asset', () => {
    expect(pageContextLabel({ type: 'asset_detail', assetId: 'a-1' }, nameOf)).toEqual({
      kind: 'asset',
      name: 'Interview.mp4',
    });
  });
  it('falls back to no name when the record is not cached', () => {
    expect(pageContextLabel({ type: 'asset_detail', assetId: 'a-2' }, nameOf)).toEqual({
      kind: 'asset',
      name: null,
    });
  });
  it('names a search only when it has a query', () => {
    expect(pageContextLabel({ type: 'search', query: ' election ' }, nameOf)).toEqual({
      kind: 'search',
      query: 'election',
    });
    expect(pageContextLabel({ type: 'search', query: '' }, nameOf)).toBeNull();
  });
  it('covers pipelines and collections', () => {
    expect(pageContextLabel({ type: 'canvas', pipelineId: 'p-1' }, nameOf)).toEqual({
      kind: 'pipeline',
      name: null,
    });
    expect(pageContextLabel({ type: 'collection', collectionId: 'c-1' }, nameOf)).toEqual({
      kind: 'collection',
      name: null,
    });
  });
  it('gives no chip for pages without a subject', () => {
    expect(pageContextLabel({ type: 'dashboard' }, nameOf)).toBeNull();
    expect(pageContextLabel({ type: 'settings' }, nameOf)).toBeNull();
    expect(pageContextLabel(null, nameOf)).toBeNull();
  });
});

describe('cachedDisplayName', () => {
  it('reads name, title or displayName, at the top or under data', () => {
    expect(cachedDisplayName({ name: 'A' })).toBe('A');
    expect(cachedDisplayName({ title: ' B ' })).toBe('B');
    expect(cachedDisplayName({ data: { displayName: 'C' } })).toBe('C');
  });
  it('returns null for anything else', () => {
    expect(cachedDisplayName(undefined)).toBeNull();
    expect(cachedDisplayName({ name: '' })).toBeNull();
    expect(cachedDisplayName('x')).toBeNull();
  });
});
