/**
 * The wire → `EntityTypePresentation` mapper.
 *
 * This exists because of a hole a mutation run found: every consumer of the Block takes an
 * already-built `EntityTypePresentation`, so the mapper's narrowing of `listColumns` from
 * `unknown` was observable through no test at all. Deleting the assignment left the card
 * model's nineteen rows green while no card would ever have shown a column.
 *
 * The narrowing is not paranoia. Each entry is used as a BINDING PATH, so a non-string
 * resolves to nothing while still occupying one of the card's three column slots — a blank
 * cell where the author asked for a value. The backend read drops the same shapes; this is
 * the second half of one rule, on the other side of the wire, and the two are tested
 * separately because either one alone would let it through.
 */

import { describe, expect, it } from 'vitest';

import { readFieldFormats, toPresentation } from '..';

describe('toPresentation', () => {
  it('carries the authored column order through unchanged', () => {
    // Non-alphabetical on purpose: a sort would look correct against ['a','b','c'].
    const presentation = toPresentation({ listColumns: ['venue', 'airDate', 'episodeNumber'] });

    expect(presentation?.listColumns).toEqual(['venue', 'airDate', 'episodeNumber']);
  });

  it('drops entries that are not usable binding paths', () => {
    const presentation = toPresentation({
      listColumns: ['role', '', null, 7, { nested: true }, [], 'name'],
    });

    expect(presentation?.listColumns).toEqual(['role', 'name']);
  });

  it('leaves the field ABSENT rather than empty when nothing survives', () => {
    /*
      One representation for "named no columns". An `[]` and an absent key would be two ways
      to say the same thing, and a consumer testing `presentation.listColumns?.length` versus
      `'listColumns' in presentation` would then disagree about the same type.
    */
    const presentation = toPresentation({ listColumns: [null, 3] });

    expect(presentation?.listColumns).toBeUndefined();
    expect(presentation).not.toHaveProperty('listColumns');
  });

  it('survives a non-array where an array was expected', () => {
    // A hand-written DynamoDB row, or a wire shape from a version that predates the field.
    expect(toPresentation({ listColumns: 'role' })?.listColumns).toBeUndefined();
    expect(toPresentation({ listColumns: undefined })?.listColumns).toBeUndefined();
  });

  it('keeps a null Block null — that is what the no-Block branch reads', () => {
    // `presentation === null` is what the surface's "fall back to type-name identity" branch
    // keys off, so a mapper that returned `{}` for an absent block would defeat it.
    expect(toPresentation(null)).toBeNull();
    expect(toPresentation(undefined)).toBeNull();
  });

  it('a Block carrying ONLY columns is still a Block, not null', () => {
    const presentation = toPresentation({ listColumns: ['role'] });

    expect(presentation).not.toBeNull();
    expect(presentation?.titleField).toBeUndefined();
  });

  it('carries the display list in order and drops what is not an entry', () => {
    expect(
      toPresentation({
        fieldDisplay: [
          { name: 'summary', show: 'card' },
          { name: 'personId', show: 'hidden' },
          { name: 'status', show: 'more' },
          { name: '', show: 'more' },
          3,
          { name: 'plain' },
        ],
        unnamedKeys: 'hidden',
      })
    ).toEqual({
      fieldDisplay: [
        { name: 'summary', show: 'card' },
        { name: 'personId', show: 'hidden' },
        { name: 'status', show: 'more' },
        { name: 'plain', show: 'card' },
      ],
      unnamedKeys: 'hidden',
    });
  });

  it('leaves the list and the pick absent when the wire sends none, null included', () => {
    expect(toPresentation({ fieldDisplay: null, unnamedKeys: null })).toEqual({});
    expect(toPresentation({ fieldDisplay: [], unnamedKeys: 'more' })).toEqual({});
  });

  it('still maps the four fields it always did', () => {
    expect(
      toPresentation({
        titleField: 'name',
        subtitleField: 'role',
        thumbnailField: 'headshot',
        color: 'blue',
        listColumns: ['role'],
      })
    ).toEqual({
      titleField: 'name',
      subtitleField: 'role',
      thumbnailField: 'headshot',
      color: 'blue',
      listColumns: ['role'],
    });
  });
});

describe('toPresentation fieldFormats', () => {
  it('carries the type read’s fieldFormats beside the display list', () => {
    expect(
      toPresentation({ fieldFormats: { weight: { type: 'integer', unit: 'bytes' } } })?.fieldFormats
    ).toEqual({ weight: { type: 'integer', unit: 'bytes' } });
  });

  it('leaves fieldFormats ABSENT when the read carries none', () => {
    expect(toPresentation({ listColumns: ['a'] })).not.toHaveProperty('fieldFormats');
  });
});

describe('readFieldFormats', () => {
  it('reads each field’s catalog type and unit', () => {
    expect(
      readFieldFormats({
        weight: { type: 'integer', unit: 'bytes' },
        note: { type: 'string', unit: null },
        rate: { type: 'number' },
      })
    ).toEqual({
      weight: { type: 'integer', unit: 'bytes' },
      note: { type: 'string', unit: null },
      rate: { type: 'number', unit: null },
    });
  });

  it('reads the value names of an enum field, and none when there are none', () => {
    expect(
      readFieldFormats({
        kind: {
          type: 'enum',
          unit: null,
          valueNames: { human_person: { en: 'Person', fr: 'Personne' } },
        },
        plain: { type: 'enum', unit: null, valueNames: {} },
      })
    ).toEqual({
      kind: {
        type: 'enum',
        unit: null,
        valueNames: { human_person: { en: 'Person', fr: 'Personne' } },
      },
      plain: { type: 'enum', unit: null },
    });
  });

  it('drops an entry with no type, and reads a unit outside the set as no unit', () => {
    expect(
      readFieldFormats({ a: { unit: 'bytes' }, b: 'x', c: null, d: { type: 'number', unit: 'm' } })
    ).toEqual({ d: { type: 'number', unit: null } });
  });

  it('reads anything that is not a map as no formats', () => {
    expect(readFieldFormats(undefined)).toEqual({});
    expect(readFieldFormats(['a'])).toEqual({});
    expect(readFieldFormats('weight')).toEqual({});
  });
});
