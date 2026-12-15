import { describe, expect, it } from 'vitest';
import { makeCollection } from '../../__tests__/fixtures';
import {
  hasLevel,
  toCollectionCardData,
  toCollectionSummaries,
  toCollectionSummary,
} from '../collectionSummary';
import type { AccessLevel } from '../../types';

const withLevel = (level: AccessLevel, canDelete = false) =>
  makeCollection({ myPermission: { level, sourceId: null, inherited: false, canDelete } });

describe('toCollectionSummary', () => {
  it('maps every field the cards and dialogs read from the wire collection', () => {
    const summary = toCollectionSummary(
      makeCollection({
        id: 'c-9',
        name: 'Reel',
        description: 'd',
        parentId: 'p-1',
        path: ['root', 'p-1'],
        version: 7,
        typeId: 'voice-training-set',
        inherit: false,
        shareCount: 2,
      })
    );
    expect(summary).toMatchObject({
      id: 'c-9',
      name: 'Reel',
      description: 'd',
      parentId: 'p-1',
      path: ['root', 'p-1'],
      version: 7,
      typeId: 'voice-training-set',
      inherit: false,
      shareCount: 2,
      itemCount: 45,
      subCollectionCount: 3,
      subtreeItemCount: 61,
    });
  });

  it('is shared exactly when there is a grant', () => {
    expect(toCollectionSummary(makeCollection({ shareCount: 0 })).isShared).toBe(false);
    expect(toCollectionSummary(makeCollection({ shareCount: 1 })).isShared).toBe(true);
  });

  it('takes the favorite flag from the option, then the row, then false', () => {
    expect(toCollectionSummary(makeCollection()).isFavorite).toBe(false);
    expect(toCollectionSummary(makeCollection({ favorite: true })).isFavorite).toBe(true);
    expect(
      toCollectionSummary(makeCollection({ favorite: true }), { isFavorite: false }).isFavorite
    ).toBe(false);
  });

  it.each<[AccessLevel, boolean, boolean, boolean]>([
    ['viewer', false, false, false],
    ['contributor', true, false, false],
    ['editor', true, true, false],
    ['admin', true, true, true],
    ['owner', true, true, true],
  ])('%s: contribute=%s edit=%s share=%s', (level, contribute, edit, share) => {
    const summary = toCollectionSummary(withLevel(level));
    expect(summary.myLevel).toBe(level);
    expect(summary.canContribute).toBe(contribute);
    expect(summary.canEdit).toBe(edit);
    expect(summary.canShare).toBe(share);
  });

  it('never derives delete from the level: an admin grant cannot delete', () => {
    expect(toCollectionSummary(withLevel('admin', false)).canDelete).toBe(false);
    expect(toCollectionSummary(withLevel('viewer', true)).canDelete).toBe(true);
  });

  it('carries the inherited flag of the caller access', () => {
    const inherited = makeCollection({
      myPermission: { level: 'editor', sourceId: 'p-1', inherited: true, canDelete: false },
    });
    expect(toCollectionSummary(inherited).accessInherited).toBe(true);
  });

  it('maps lists', () => {
    expect(
      toCollectionSummaries([makeCollection({ id: 'a' }), makeCollection({ id: 'b' })]).map(
        (c) => c.id
      )
    ).toEqual(['a', 'b']);
  });
});

describe('toCollectionCardData', () => {
  it('adds the display facts without touching the summary fields', () => {
    const card = toCollectionCardData(makeCollection(), {
      ownerName: 'Alice',
      coverImage: 'https://x/c.jpg',
      isFavorite: true,
    });
    expect(card.ownerName).toBe('Alice');
    expect(card.coverImage).toBe('https://x/c.jpg');
    expect(card.isFavorite).toBe(true);
    expect(card.id).toBe('c-1');
  });

  it('leaves the owner name absent rather than inventing one', () => {
    expect(toCollectionCardData(makeCollection()).ownerName).toBeUndefined();
  });
});

describe('hasLevel', () => {
  it('orders the levels', () => {
    expect(hasLevel('editor', 'contributor')).toBe(true);
    expect(hasLevel('contributor', 'editor')).toBe(false);
    expect(hasLevel('owner', 'admin')).toBe(true);
  });

  it('refuses an unknown or missing level', () => {
    expect(hasLevel(undefined, 'viewer')).toBe(false);
    expect(hasLevel(null, 'viewer')).toBe(false);
  });
});
