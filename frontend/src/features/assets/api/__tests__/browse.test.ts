/**
 * Assets browse — the `POST /search` contract the assets page sends.
 *
 * Tested as pure functions: the request body is the one thing a page test cannot see, and
 * a key omitted here (no `types`, so moments crowd the page; no `fields`, so the Fields
 * menu changes nothing server-side) looks exactly like a server that ignored it.
 */
import { describe, expect, it } from 'vitest';
import {
  ASSET_BROWSE_BASE_FIELDS,
  ASSET_BROWSE_DEFAULT_SORT,
  availableBrowseSorts,
  buildAssetBrowseBody,
  CARD_FIELD_TO_SERVER_FIELDS,
  resolveServerSort,
  serverFieldsFor,
  titleSortFieldId,
} from '../browse';
import type { SearchCapabilities } from '@/features/search/types';

const withTitleSort = {
  sorts: [{ fieldId: 'fld-system-asset-base-title' }, { fieldId: 'asset.createdAt' }],
} as SearchCapabilities;
const withoutTitleSort = { sorts: [{ fieldId: 'asset.createdAt' }] } as SearchCapabilities;

describe('default order', () => {
  it('is newest created first', () => {
    expect(ASSET_BROWSE_DEFAULT_SORT).toEqual({ field: 'dateCreated', order: 'desc' });
  });
});

describe('resolveServerSort', () => {
  it('maps the date sorts to the intrinsic server keys', () => {
    expect(resolveServerSort('dateCreated', undefined)).toBe('createdAt');
    expect(resolveServerSort('dateModified', undefined)).toBe('updatedAt');
  });

  it("maps name to the profile's own title sort", () => {
    expect(resolveServerSort('name', withTitleSort)).toBe('fld-system-asset-base-title');
  });

  it('cannot serve name when the profile offers no title sort', () => {
    expect(resolveServerSort('name', withoutTitleSort)).toBeNull();
    expect(titleSortFieldId(undefined)).toBeNull();
  });

  it('does not mistake a field merely containing "title" for the title sort', () => {
    const caps = { sorts: [{ fieldId: 'fld-x-subtitle-lang' }] } as SearchCapabilities;
    expect(titleSortFieldId(caps)).toBeNull();
  });
});

describe('availableBrowseSorts', () => {
  it('offers only what the profile can serve, in menu order', () => {
    expect(availableBrowseSorts(withTitleSort)).toEqual(['dateCreated', 'dateModified', 'name']);
    expect(availableBrowseSorts(withoutTitleSort)).toEqual(['dateCreated', 'dateModified']);
  });
});

describe('serverFieldsFor', () => {
  it('always includes what every card needs', () => {
    const fields = serverFieldsFor([]);
    for (const base of ASSET_BROWSE_BASE_FIELDS) expect(fields).toContain(base);
  });

  it('adds the document fields behind each selected menu entry', () => {
    const fields = serverFieldsFor(['tags', 'owner', 'dimensions']);
    expect(fields).toEqual(
      expect.arrayContaining(['tags', 'createdBy', 'metadata.technical.video'])
    );
  });

  it('does not fetch a field that was not selected', () => {
    expect(serverFieldsFor(['filename'])).not.toContain('tags');
  });

  it('is independent of menu order and free of duplicates', () => {
    const a = serverFieldsFor(['duration', 'fileSize', 'tags']);
    const b = serverFieldsFor(['tags', 'fileSize', 'duration']);
    expect(a).toEqual(b);
    expect(new Set(a).size).toBe(a.length);
  });

  it('maps every menu entry (an unmapped one would silently fetch nothing)', () => {
    // `description` is the one deliberate gap: the asset search document does not carry it.
    const unmapped = Object.entries(CARD_FIELD_TO_SERVER_FIELDS)
      .filter(([, fields]) => fields.length === 0)
      .map(([id]) => id);
    expect(unmapped).toEqual(['description']);
  });
});

describe('buildAssetBrowseBody', () => {
  const request = { sort: 'createdAt', order: 'desc' as const, fields: ['title', 'tags'] };

  it('asks for assets only, in the requested order, with the requested fields', () => {
    expect(buildAssetBrowseBody(request)).toMatchObject({
      types: ['asset'],
      sort: 'createdAt',
      order: 'desc',
      fields: ['title', 'tags'],
    });
  });

  it('sends no query text by default — a browse, not a search', () => {
    expect(buildAssetBrowseBody(request)).not.toHaveProperty('q');
  });

  it('forwards the cursor', () => {
    expect(buildAssetBrowseBody(request, 'abc')).toMatchObject({ cursor: 'abc' });
  });

  it('forwards server-side params verbatim', () => {
    const body = buildAssetBrowseBody({
      ...request,
      params: {
        q: 'sunset',
        profileId: 'sp-1',
        filters: { values: { 'asset.assetType': ['video'] } },
      },
    });
    expect(body).toMatchObject({
      q: 'sunset',
      profileId: 'sp-1',
      filters: { values: { 'asset.assetType': ['video'] } },
      types: ['asset'],
    });
  });

  it('omits fields entirely when none are requested', () => {
    expect(buildAssetBrowseBody({ ...request, fields: [] })).not.toHaveProperty('fields');
  });
});
