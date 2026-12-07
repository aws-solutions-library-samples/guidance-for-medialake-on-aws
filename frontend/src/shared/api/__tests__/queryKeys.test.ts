/**
 * Query Keys Factory Tests
 *
 * Tests for the createQueryKeys factory and pre-built keys.
 */

import { describe, it, expect } from 'vitest';
import { createQueryKeys, matchesQueryKey, createQueryPredicate } from '../queryKeys';

// A representative factory instance. The previously pre-built `assetKeys` now
// lives in the assets feature (single source of truth); these factory/utility
// tests only need a sample instance.
const assetKeys = createQueryKeys<{ status?: string; type?: string }>('assets');

describe('createQueryKeys', () => {
  const testKeys = createQueryKeys<{ status?: string; type?: string }>('test-resource');

  describe('all', () => {
    it('returns the base key array', () => {
      expect(testKeys.all).toEqual(['test-resource']);
    });

    it('returns a readonly array', () => {
      // TypeScript compile-time check - this should be readonly
      const key: readonly string[] = testKeys.all;
      expect(key).toEqual(['test-resource']);
    });
  });

  describe('lists', () => {
    it('returns key for all lists', () => {
      expect(testKeys.lists()).toEqual(['test-resource', 'list']);
    });
  });

  describe('list', () => {
    it('returns key with filters', () => {
      const filters = { status: 'active', type: 'video' };
      expect(testKeys.list(filters)).toEqual(['test-resource', 'list', filters]);
    });

    it('returns key with empty filters', () => {
      expect(testKeys.list({})).toEqual(['test-resource', 'list', {}]);
    });
  });

  describe('details', () => {
    it('returns key for all details', () => {
      expect(testKeys.details()).toEqual(['test-resource', 'detail']);
    });
  });

  describe('detail', () => {
    it('returns key for specific entity', () => {
      expect(testKeys.detail('123')).toEqual(['test-resource', 'detail', '123']);
    });

    it('handles UUID-style IDs', () => {
      const uuid = '550e8400-e29b-41d4-a716-446655440000';
      expect(testKeys.detail(uuid)).toEqual(['test-resource', 'detail', uuid]);
    });
  });

  describe('custom', () => {
    it('returns key with custom parts', () => {
      expect(testKeys.custom('stats')).toEqual(['test-resource', 'stats']);
    });

    it('returns key with multiple custom parts', () => {
      expect(testKeys.custom('stats', 'daily', '2024')).toEqual([
        'test-resource',
        'stats',
        'daily',
        '2024',
      ]);
    });
  });
});

describe('matchesQueryKey', () => {
  it('returns true when query key starts with pattern', () => {
    const queryKey = ['assets', 'detail', '123'];
    const pattern = ['assets', 'detail'];
    expect(matchesQueryKey(queryKey, pattern)).toBe(true);
  });

  it('returns true for exact match', () => {
    const queryKey = ['assets', 'list'];
    const pattern = ['assets', 'list'];
    expect(matchesQueryKey(queryKey, pattern)).toBe(true);
  });

  it('returns false when pattern is longer', () => {
    const queryKey = ['assets'];
    const pattern = ['assets', 'list'];
    expect(matchesQueryKey(queryKey, pattern)).toBe(false);
  });

  it('returns false when pattern does not match', () => {
    const queryKey = ['collections', 'list'];
    const pattern = ['assets', 'list'];
    expect(matchesQueryKey(queryKey, pattern)).toBe(false);
  });

  it('handles object comparison in keys', () => {
    const filters = { status: 'active' };
    const queryKey = ['assets', 'list', filters];
    const pattern = ['assets', 'list', { status: 'active' }];
    expect(matchesQueryKey(queryKey, pattern)).toBe(true);
  });

  it('returns false for different object values', () => {
    const queryKey = ['assets', 'list', { status: 'active' }];
    const pattern = ['assets', 'list', { status: 'inactive' }];
    expect(matchesQueryKey(queryKey, pattern)).toBe(false);
  });
});

describe('createQueryPredicate', () => {
  it('creates a predicate function', () => {
    const predicate = createQueryPredicate(['assets']);
    expect(typeof predicate).toBe('function');
  });

  it('predicate returns true for matching queries', () => {
    const predicate = createQueryPredicate(['assets']);
    expect(predicate({ queryKey: ['assets', 'list'] })).toBe(true);
    expect(predicate({ queryKey: ['assets', 'detail', '123'] })).toBe(true);
  });

  it('predicate returns false for non-matching queries', () => {
    const predicate = createQueryPredicate(['assets']);
    expect(predicate({ queryKey: ['collections', 'list'] })).toBe(false);
  });
});

describe('Query Key Hierarchical Invalidation', () => {
  /**
   * Property: Invalidating a parent key should match all child queries
   */
  it('all key matches all descendant keys', () => {
    const pattern = assetKeys.all;

    // All these should match
    expect(matchesQueryKey(assetKeys.lists(), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.list({}), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.details(), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.detail('123'), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.custom('stats'), pattern)).toBe(true);
  });

  it('lists key matches all list queries but not detail queries', () => {
    const pattern = assetKeys.lists();

    expect(matchesQueryKey(assetKeys.list({}), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.list({ status: 'active' }), pattern)).toBe(true);

    // Should not match detail queries
    expect(matchesQueryKey(assetKeys.detail('123'), pattern)).toBe(false);
  });

  it('details key matches all detail queries but not list queries', () => {
    const pattern = assetKeys.details();

    expect(matchesQueryKey(assetKeys.detail('123'), pattern)).toBe(true);
    expect(matchesQueryKey(assetKeys.detail('456'), pattern)).toBe(true);

    // Should not match list queries
    expect(matchesQueryKey(assetKeys.list({}), pattern)).toBe(false);
  });

  it('specific detail key only matches that exact entity', () => {
    const pattern = assetKeys.detail('123');

    expect(matchesQueryKey(assetKeys.detail('123'), pattern)).toBe(true);

    // Should not match other details
    expect(matchesQueryKey(assetKeys.detail('456'), pattern)).toBe(false);
  });
});
