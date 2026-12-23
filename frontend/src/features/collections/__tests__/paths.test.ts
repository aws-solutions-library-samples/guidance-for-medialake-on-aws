import { describe, expect, it } from 'vitest';
import {
  COLLECTIONS_LIST_PATTERN,
  COLLECTIONS_SECTION_PATTERN,
  collectionDetailPath,
  collectionIdFromPath,
} from '../paths';

describe('collection paths', () => {
  it('reads the id from a collection page only', () => {
    expect(collectionIdFromPath('/collections/c-1')).toBe('c-1');
    expect(collectionIdFromPath('/collections/c-1/')).toBe('c-1');
    expect(collectionIdFromPath('/collections')).toBeNull();
    expect(collectionIdFromPath('/collections/types')).toBeNull();
    expect(collectionIdFromPath('/collections/orphaned')).toBeNull();
    expect(collectionIdFromPath('/assets/a-1')).toBeNull();
  });

  it('round-trips an id that needs encoding', () => {
    expect(collectionIdFromPath(collectionDetailPath('a b'))).toBe('a b');
  });

  it('matches the section and the list page', () => {
    expect(COLLECTIONS_SECTION_PATTERN.test('/collections/orphaned')).toBe(true);
    expect(COLLECTIONS_SECTION_PATTERN.test('/collectionsx')).toBe(false);
    expect(COLLECTIONS_LIST_PATTERN.test('/collections')).toBe(true);
    expect(COLLECTIONS_LIST_PATTERN.test('/collections/')).toBe(true);
    expect(COLLECTIONS_LIST_PATTERN.test('/collections/c-1')).toBe(false);
  });
});
