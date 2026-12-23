/**
 * The entity card model.
 *
 * What is pinned here is the AC's load-bearing claim — *cards for different types render
 * visibly differently with **no per-type card code*** — which as a testable statement means:
 * the model is a function of the type's Presentation Block and the entity's values, and of
 * nothing else. So the suite drives two DIFFERENT Blocks through the SAME function and shows
 * the output differs, and drives the same Block through two slugs and shows it does not.
 *
 * Plus the two column rules that are easy to get wrong and expensive to get wrong:
 * the author's order survives, and a miss keeps its slot.
 */

import { describe, expect, it } from 'vitest';

import type { EntityTypePresentation } from '../../api';
import type { Entity } from '../../types';
import {
  MAX_SUMMARY_COLUMNS,
  entityCardColumnPaths,
  entityCardModel,
  summaryColumns,
  entityCardPlace,
  playableArtData,
} from '../entityCard';
import { MAP_KEY_ART } from '../keyArt';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'ent-1',
    entityTypeId: 'episode',
    name: 'The Reckoning',
    aliases: [],
    externalIds: {},
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-02T00:00:00Z',
    ...overrides,
  } as Entity;
}

describe('the card title', () => {
  it('prefers the Block pointer over the entity name', () => {
    const model = entityCardModel(
      entity({ metadata: { productionTitle: 'Ep. 7 — The Reckoning' } }),
      { titleField: 'productionTitle' },
      'Episode'
    );

    expect(model.title).toBe('Ep. 7 — The Reckoning');
  });

  it('falls back to the name when the pointer misses', () => {
    const model = entityCardModel(entity(), { titleField: 'productionTitle' }, 'Episode');

    expect(model.title).toBe('The Reckoning');
  });

  it('falls back to the type label when there is nothing else, never to blank', () => {
    // A card with no title is a card nobody can identify. The type label is the last honest
    // thing available, and it is what the "no Block → type-name identity" means here.
    const model = entityCardModel(entity({ name: '' }), null, 'Episode');

    expect(model.title).toBe('Episode');
  });
});

describe('the card subtitle', () => {
  it('resolves the Block pointer', () => {
    const model = entityCardModel(
      entity({ metadata: { airDate: '2026-03-04' } }),
      { subtitleField: 'airDate' },
      'Episode'
    );

    expect(model.subtitle).toBe('2026-03-04');
  });

  it('is null rather than empty when the pointer misses', () => {
    /*
      `null` and `''` are different instructions to the component: null means render no
      subtitle ELEMENT, and an empty string means render an empty one — which in a card grid
      is a blank line that pushes every sibling's columns out of alignment.
    */
    const model = entityCardModel(entity(), { subtitleField: 'airDate' }, 'Episode');

    expect(model.subtitle).toBeNull();
  });

  it('is null when the type has no Block at all', () => {
    expect(entityCardModel(entity(), null, 'Episode').subtitle).toBeNull();
  });

  it('goes through the value formatter, so it never shows a raw enum', () => {
    /*
      The seeded `person` Block points its subtitle at `identityKind`, whose stored value is
      the enum `human_person`. Unformatted, the card's most prominent secondary line read
      `human_person` while the labelled row below it read "Person" — the same field, on the
      same card, spelled two ways, with the unfriendly spelling in the larger slot.
    */
    const model = entityCardModel(
      entity({ metadata: { identityKind: 'human_person' } }),
      { subtitleField: 'identityKind' },
      'Person',
      undefined,
      (path, value) => (path === 'identityKind' && value === 'human_person' ? 'Person' : value)
    );

    expect(model.subtitle).toBe('Person');
  });

  it('is dropped when a summary row already shows the same field', () => {
    /*
      The `titleField` rule pointed the other way. `person` names `identityKind` as BOTH its
      subtitle and a list column, so keeping both makes the card read "Person / Identity kind
      Person". The labelled pair is strictly more informative, so the bare line is what goes.
    */
    const model = entityCardModel(
      entity({ metadata: { identityKind: 'human_person' } }),
      { subtitleField: 'identityKind', listColumns: ['identityKind'] },
      'Person'
    );

    expect(model.columns.map((c) => c.id)).toEqual(['identityKind']);
    expect(model.subtitle).toBeNull();
  });

  it('is KEPT when the Block names a subtitle it does not also list as a column', () => {
    // The suppression above must remove duplication, not the subtitle feature.
    const model = entityCardModel(
      entity({ metadata: { airDate: '2026-03-04', venue: 'Studio 4' } }),
      { subtitleField: 'airDate', listColumns: ['venue'] },
      'Episode'
    );

    expect(model.subtitle).toBe('2026-03-04');
  });

  it('falls back to the identity kind only when the Block names no subtitle', () => {
    const model = entityCardModel(entity(), { listColumns: ['aliases'] }, 'Person', {
      kindLabel: 'Person',
      verification: null,
    });

    expect(model.subtitle).toBe('Person');
  });
});

describe('the card description', () => {
  const summary =
    'The Finance Minister defended the spring statement. She said borrowing would fall next year.';

  it('reads a flat description', () => {
    const model = entityCardModel(entity({ metadata: { description: summary } }), null, 'Episode');

    expect(model.description).toBe(summary);
  });

  it('reads the description from the own-type namespace (entity.interview)', () => {
    // How the live pipeline's governed write stores it: the value lives in the
    // `entity.interview` block, and a card must not need a per-type rule to find it.
    const model = entityCardModel(
      entity({
        entityTypeId: 'interview',
        metadata: { 'entity.interview': { description: summary } },
      }),
      null,
      'Interview'
    );

    expect(model.description).toBe(summary);
  });

  it('is null when it only repeats the title or the subtitle', () => {
    // An unsummarized interview stores its short boundary line, often the title itself.
    const sameAsTitle = entityCardModel(
      entity({ metadata: { description: 'The Reckoning' } }),
      null,
      'Episode'
    );
    const sameAsSubtitle = entityCardModel(
      entity({ metadata: { description: '2026-03-04', airDate: '2026-03-04' } }),
      { subtitleField: 'airDate' },
      'Episode'
    );

    expect(sameAsTitle.description).toBeNull();
    expect(sameAsSubtitle.description).toBeNull();
  });

  it('is null when blank or absent', () => {
    expect(
      entityCardModel(entity({ metadata: { description: '   ' } }), null, 'Episode').description
    ).toBeNull();
    expect(entityCardModel(entity(), null, 'Episode').description).toBeNull();
  });
});

describe('the identity fallback', () => {
  it('carries a monogram even when a thumbnail resolves', () => {
    /*
      "never a broken image" is the AC. The monogram is computed unconditionally so the
      component can swap to it on the img's `onError` WITHOUT a second derivation pass — if it
      had to compute one at error time it would need the Block and the entity, neither of
      which an error handler has.
    */
    const model = entityCardModel(
      entity({ metadata: { still: 'https://cdn.example/still.jpg' } }),
      { thumbnailField: 'still' },
      'Episode'
    );

    expect(model.thumbnail).toBe('https://cdn.example/still.jpg');
    expect(model.monogram).toBeTruthy();
  });

  it('reports no thumbnail as null — the documented default, not a failure', () => {
    // `GET /entities` emits no thumbnail at all today, so this is the ordinary case rather
    // than the exception, and the model says so plainly instead of encoding an error.
    const model = entityCardModel(entity(), { thumbnailField: 'still' }, 'Episode');

    expect(model.thumbnail).toBeNull();
    expect(model.monogram).toBeTruthy();
  });

  it('takes the monogram from the RESOLVED title, not from the raw name', () => {
    // The monogram sits beside the title. Deriving it from a different string than the one
    // rendered reads as a bug even when both are individually correct.
    const model = entityCardModel(
      entity({ name: 'The Reckoning', metadata: { productionTitle: 'Zebra Cut' } }),
      { titleField: 'productionTitle' },
      'Episode'
    );

    expect(model.title).toBe('Zebra Cut');
    expect(model.monogram.toUpperCase()).toContain('Z');
  });
});

describe('the summary columns', () => {
  const block: EntityTypePresentation = { listColumns: ['episodeNumber', 'airDate', 'venue'] };

  it('keeps the author’s order', () => {
    // Deliberately NON-alphabetical: a sort would look correct against ['a','b','c']. Order
    // is the only thing `listColumns` says, so a consumer that re-derives it has discarded
    // the field's entire content.
    const model = entityCardModel(
      entity({ metadata: { episodeNumber: '7', airDate: '2026-03-04', venue: 'Studio 4' } }),
      { listColumns: ['venue', 'episodeNumber', 'airDate'] },
      'Episode'
    );

    expect(model.columns.map((column) => column.id)).toEqual(['venue', 'episodeNumber', 'airDate']);
  });

  it(`shows at most ${MAX_SUMMARY_COLUMNS}, taking the first named`, () => {
    const model = entityCardModel(entity(), { listColumns: ['a', 'b', 'c', 'd', 'e'] }, 'Episode');

    expect(model.columns).toHaveLength(MAX_SUMMARY_COLUMNS);
    expect(model.columns.map((column) => column.id)).toEqual(['a', 'b', 'c']);
  });

  it('keeps a MISSING column’s slot instead of promoting the next one', () => {
    /*
      The rule this suite exists for. Taking "the first three that resolve" would make two
      entities of the same type show different columns, so the grid stops being scannable —
      which is the entire purpose of summary columns. The slot survives with a null value and
      the component renders a dash.
    */
    const model = entityCardModel(
      entity({ metadata: { episodeNumber: '7', venue: 'Studio 4' } }),
      block,
      'Episode'
    );

    expect(model.columns).toEqual([
      { id: 'episodeNumber', label: 'Episode number', value: '7' },
      { id: 'airDate', label: 'Air date', value: null },
      { id: 'venue', label: 'Venue', value: 'Studio 4' },
    ]);
  });

  it('labels a dotted path by its LAST segment', () => {
    // A namespaced path is `schemaId.field`. "Sch 123 air date" is not a column heading.
    const model = entityCardModel(
      entity({ metadata: { 'sch-episode': { airDate: '2026-03-04' } } }),
      { listColumns: ['sch-episode.airDate'] },
      'Episode'
    );

    expect(model.columns[0]).toEqual({
      id: 'sch-episode.airDate',
      label: 'Air date',
      value: '2026-03-04',
    });
  });

  it('renders an ARRAY column as a joined list, not a dash', () => {
    /*
      BLOCKING, found by review. The seeded `person` type names `aliases` as its third
      `listColumns` entry, and `resolveBinding`'s coercion treats an array as ABSENT — correctly,
      because a page title cannot be a list. So every person card showed `name · role · —`
      forever, on every deployment, and no test noticed because none constructed a column over
      an array value. The Schema Builder's List Columns picker offers every field type with no
      filter, so tenant authors hit the same wall.
    */
    const model = entityCardModel(
      entity({ aliases: ['Bob', 'Robert'] }),
      { listColumns: ['aliases'] },
      'Person'
    );

    expect(model.columns[0]).toEqual({ id: 'aliases', label: 'Aliases', value: 'Bob, Robert' });
  });

  it('renders an array in METADATA as a joined list too', () => {
    // The same value one arm deeper: a governed field lives at `metadata[namespace][field]`,
    // which is where a real `aliases` on a tenant type would be.
    const model = entityCardModel(
      entity({ metadata: { 'sch-person': { nicknames: ['Bo', 'Bobby'] } } }),
      { listColumns: ['nicknames'] },
      'Person'
    );

    expect(model.columns[0]?.value).toBe('Bo, Bobby');
  });

  it('still shows a dash for an array of things it cannot render', () => {
    // Joining `[object Object]`s is worse than a dash, so an all-non-primitive array is still
    // absent. This is the boundary of the fix above, and without it "arrays are values now"
    // would be too broad a rule.
    const model = entityCardModel(
      entity({ metadata: { tags: [{ nested: true }, null] } }),
      { listColumns: ['tags'] },
      'Person'
    );

    expect(model.columns[0]?.value).toBeNull();
  });

  it('drops the unrenderable entries from a MIXED array', () => {
    const model = entityCardModel(
      entity({ metadata: { tags: ['keep', { nested: true }, '', 'also'] } }),
      { listColumns: ['tags'] },
      'Person'
    );

    expect(model.columns[0]?.value).toBe('keep, also');
  });

  it('shows no columns when the type named none', () => {
    expect(entityCardModel(entity(), { titleField: 'name' }, 'Episode').columns).toEqual([]);
  });

  it('shows no columns when the type has no Block', () => {
    expect(entityCardModel(entity(), null, 'Episode').columns).toEqual([]);
  });

  it('is callable on its own, for the surface’s shared column header', () => {
    // A list/table view shows the same columns for the same type, so the slot rule has to be
    // reachable without building a whole card.
    expect(summaryColumns(entity({ metadata: { venue: 'Studio 4' } }), block)).toHaveLength(3);
  });
});

describe('no per-type card code — the AC, as a property', () => {
  it('two types with different Blocks produce different models from ONE function', () => {
    /*
      This is the whole story. Before it, per-type rendering was a hardcoded registry of six
      slugs; a tenant type authored in the Schema Builder got the generic fallback no matter
      what its Block said. Here the SAME function produces two different cards because the
      two Blocks differ — no branch anywhere names either slug.
    */
    const shared = { metadata: { seasonNumber: '2', airDate: '2026-03-04', venue: 'Studio 4' } };

    const episode = entityCardModel(
      entity({ ...shared, entityTypeId: 'episode' }),
      { subtitleField: 'airDate', listColumns: ['venue'] },
      'Episode'
    );
    const season = entityCardModel(
      entity({ ...shared, entityTypeId: 'season' }),
      { subtitleField: 'seasonNumber', listColumns: ['venue', 'airDate'] },
      'Season'
    );

    expect(episode.subtitle).not.toBe(season.subtitle);
    expect(episode.columns.map((c) => c.id)).not.toEqual(season.columns.map((c) => c.id));
  });

  it('the same Block on two different slugs produces the same CONTENT', () => {
    /*
      The other direction, and it is the one that proves there is no hidden per-type branch:
      identical Blocks and identical values must give identical content on any two slugs. The
      visible difference between types then comes from the identity tint/icon/chip, which are
      keyed on `typeSlug` — carried here, applied by the component, and covered by the
      contrast gate.
    */
    const block: EntityTypePresentation = { subtitleField: 'airDate', listColumns: ['venue'] };
    const values = { metadata: { airDate: '2026-03-04', venue: 'Studio 4' } };

    const one = entityCardModel(entity({ ...values, entityTypeId: 'episode' }), block, 'X');
    const other = entityCardModel(entity({ ...values, entityTypeId: 'a-tenant-type' }), block, 'X');

    expect({ ...one, typeSlug: null }).toEqual({ ...other, typeSlug: null });
    expect(one.typeSlug).not.toBe(other.typeSlug);
  });

  it('carries the slug so the component can key identity on it without a lookup', () => {
    expect(entityCardModel(entity({ entityTypeId: 'season' }), null, 'Season').typeSlug).toBe(
      'season'
    );
  });
});

// The title's own field, and the formatter

describe('the title field is not repeated as a row', () => {
  /**
   * The seeded `person` Block names `name` in BOTH `titleField` and `listColumns`, so a
   * naive read renders the entity's name twice — once as the card title and again as a
   * labelled row. Asset cards solve the identical problem identically: `filename` is a
   * visible FIELD that renders as the title rather than as a row.
   */
  it('drops the column whose path is the title field', () => {
    const block = {
      titleField: 'name',
      listColumns: ['name', 'identityKind', 'verificationState'],
    } as never;
    const columns = summaryColumns(entity({ name: 'Ada' }), block);

    expect(columns.map((c) => c.id)).toEqual(['identityKind', 'verificationState']);
  });

  /**
   * The drop happens BEFORE the cap, so removing the title's field promotes the next
   * authored column into the freed slot instead of leaving the card a row short. For
   * `person` that is the difference between two rows and three.
   */
  it('promotes the next authored column into the freed slot', () => {
    const block = {
      titleField: 'name',
      listColumns: ['name', 'identityKind', 'verificationState', 'aliases'],
    } as never;
    const columns = summaryColumns(entity({}), block);

    expect(columns).toHaveLength(MAX_SUMMARY_COLUMNS);
    expect(columns.map((c) => c.id)).toEqual(['identityKind', 'verificationState', 'aliases']);
  });

  it('defaults the title field to `name` when the Block names none', () => {
    const block = { listColumns: ['name', 'country'] } as never;
    expect(summaryColumns(entity({}), block).map((c) => c.id)).toEqual(['country']);
  });
});

describe('the value formatter', () => {
  it('formats a resolved value without being able to invent one', () => {
    const block = { titleField: 'name', listColumns: ['identityKind', 'country'] } as never;
    const shout = (_path: string, value: string) => value.toUpperCase();
    const columns = summaryColumns(
      entity({ metadata: { identityKind: 'human_person' } }),
      block,
      shout
    );

    expect(columns[0]).toMatchObject({ id: 'identityKind', value: 'HUMAN_PERSON' });
    // A MISS stays a miss: the formatter refines display and must never fill a slot.
    expect(columns[1]).toMatchObject({ id: 'country', value: null });
  });

  it('hands the formatter the field’s catalog format, found by its last path segment', () => {
    const block: EntityTypePresentation = {
      titleField: 'name',
      listColumns: ['weight', 'notes.size', 'country'],
      fieldFormats: { weight: { type: 'integer', unit: 'bytes' }, size: { type: 'string' } },
    };
    const seen: Array<[string, unknown]> = [];
    const spy = (path: string, value: string, format?: unknown) => {
      seen.push([path, format]);
      return value;
    };
    summaryColumns(
      entity({ metadata: { weight: '612000000', notes: { size: '9' }, country: 'FR' } }),
      block,
      spy
    );

    expect(seen).toEqual([
      ['weight', { type: 'integer', unit: 'bytes' }],
      ['notes.size', { type: 'string' }],
      // A field the type read does not type has no format: the value is shown as written.
      ['country', undefined],
    ]);
  });

  it('is optional — omitting it leaves values raw', () => {
    const block = { titleField: 'name', listColumns: ['identityKind'] } as never;
    const columns = summaryColumns(entity({ metadata: { identityKind: 'human_person' } }), block);

    expect(columns[0].value).toBe('human_person');
  });
});

describe('the Fields preference (visibleColumns)', () => {
  const block: EntityTypePresentation = {
    titleField: 'name',
    listColumns: ['name', 'a', 'b', 'c', 'd'],
  };
  const values = { metadata: { a: '1', b: '2', c: '3', d: '4' } };

  it('null means NO preference — the author’s default, capped', () => {
    /*
      This is the case every user is in until they open the Fields dropdown, so it has to be
      the sensible card rather than a blank one. `name` drops as the title's field, leaving
      a,b,c,d, and the cap takes three.
    */
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, null);

    expect(model.columns.map((c) => c.id)).toEqual(['a', 'b', 'c']);
  });

  it('an omitted argument behaves the same as null', () => {
    // Every existing caller passes nothing; they must be unaffected.
    expect(entityCardModel(entity(values), block, 'X').columns.map((c) => c.id)).toEqual([
      'a',
      'b',
      'c',
    ]);
  });

  it('an explicit selection is honoured IN FULL, defeating the cap', () => {
    /*
      The asymmetry with the default, and it is deliberate: `CardMetadata` on the asset card
      says visibility is "controlled explicitly via the Fields dropdown, never silently
      truncated by card size". Capping a selection the user just made would discard a choice
      without saying so, which is worse than a tall card they asked for.
    */
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, [
      'a',
      'b',
      'c',
      'd',
    ]);

    expect(model.columns.map((c) => c.id)).toEqual(['a', 'b', 'c', 'd']);
  });

  it('renders the AUTHOR’s order, not the order of the preference list', () => {
    // A preference is a SET of choices; the Block owns sequence. Honouring list order here
    // would let the dropdown silently reorder every card.
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, ['d', 'a']);

    expect(model.columns.map((c) => c.id)).toEqual(['a', 'd']);
  });

  it('an EMPTY selection means no rows, not a fallback to the default', () => {
    // The user unchecked everything. Treating `[]` as "no preference" would silently undo it.
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, []);

    expect(model.columns).toEqual([]);
  });

  it('cannot resurrect the title’s own field', () => {
    // `name` is never offered by `entityCardColumnPaths`, but a stale stored preference could
    // still name it — and the card must not then show the title twice.
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, ['name', 'a']);

    expect(model.columns.map((c) => c.id)).toEqual(['a']);
  });

  it('ignores a path the type does not author', () => {
    // A preference stored before the Block changed. It must not invent a row.
    const model = entityCardModel(entity(values), block, 'X', undefined, undefined, ['a', 'gone']);

    expect(model.columns.map((c) => c.id)).toEqual(['a']);
  });

  it('still suppresses a subtitle whose field the preference keeps as a row', () => {
    // The dedupe reads the RESOLVED columns, so it has to follow the preference rather than
    // the author's list.
    const withSubtitle: EntityTypePresentation = { ...block, subtitleField: 'a' };

    expect(
      entityCardModel(entity(values), withSubtitle, 'X', undefined, undefined, ['a']).subtitle
    ).toBeNull();
    // Hidden as a row → the bare subtitle line is the only place left for it, so it returns.
    expect(
      entityCardModel(entity(values), withSubtitle, 'X', undefined, undefined, ['b']).subtitle
    ).toBe('1');
  });
});

describe('entityCardColumnPaths', () => {
  it('is exactly what the card can show, so the dropdown cannot drift from it', () => {
    expect(entityCardColumnPaths({ titleField: 'name', listColumns: ['name', 'a', 'b'] })).toEqual([
      'a',
      'b',
    ]);
  });

  it('defaults the title field to `name` and tolerates a type with no Block', () => {
    expect(entityCardColumnPaths({ listColumns: ['name', 'a'] })).toEqual(['a']);
    expect(entityCardColumnPaths(null)).toEqual([]);
  });
});

describe('the card art kind (entityCardArt via entityCardModel)', () => {
  /*
    The server resolves art with the card's own precedence (key art → primary
    asset → nothing) and stamps `thumbnailAssetType` ONLY when the art came from
    the primary asset. These pin the client's side of that contract: when to arm
    a player, and — more importantly — when it must not.
  */

  it('is playable video art when the primary asset is a video', () => {
    const model = entityCardModel(
      entity({
        thumbnail: '/media/thumb/t/a-9/320.webp',
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
      }),
      null,
      'Episode'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
    expect(model.thumbnail).toBe('/media/thumb/t/a-9/320.webp');
  });

  /*
    The cue. WHERE in the primary asset this entity is belongs to the asset -> entity
    EDGE, which only the detail read resolves (`primaryAssetEdge`). An interview whose
    edge says `startTime: 1832.5` opens its poster on the interview; a list item, which
    carries no edge, plays from the top exactly as before.
  */
  it("cues playable art to the primary asset edge's startTime, in seconds", () => {
    const model = entityCardModel(
      entity({
        thumbnail: '/media/thumb/t/a-9/320.webp',
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
        primaryAssetEdge: {
          relationshipId: 'r-1',
          relationshipType: 'contains-interview',
          startTime: 1832.5,
          endTime: 2410,
        },
      }),
      null,
      'Interview'
    );

    expect(model.art).toEqual({
      kind: 'video',
      assetId: 'a-9',
      cueSeconds: 1832.5,
      cueEndSeconds: 2410,
      cueParts: [{ startSeconds: 1832.5, endSeconds: 2410 }],
    });
    expect(playableArtData(model.art, model.title, model.thumbnail)).toMatchObject({
      id: 'a-9',
      type: 'video',
      cueSeconds: 1832.5,
      cueEndSeconds: 2410,
      cueParts: [{ startSeconds: 1832.5, endSeconds: 2410 }],
    });
  });

  it.each([
    ['an end before the start', { startTime: 100, endTime: 50 }, undefined],
    ['an end equal to the start', { startTime: 100, endTime: 100 }, undefined],
    ['an unreadable end', { startTime: 100, endTime: 'later' }, undefined],
    ['an end with no start (span from the top)', { endTime: 42 }, 42],
    ['a timecode-string end', { startTime: 10, endTime: '00:01:00' }, 60],
  ] as const)('reads the span end for %s', (_label, times, expected) => {
    const model = entityCardModel(
      entity({
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
        primaryAssetEdge: { relationshipId: 'r-1', relationshipType: 'x', ...times },
      }),
      null,
      'Interview'
    );
    expect(model.art.cueEndSeconds).toBe(expected);
  });

  it('reads a timecode-string startTime through the one edge-time parser', () => {
    const model = entityCardModel(
      entity({
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
        primaryAssetEdge: { relationshipId: 'r-1', relationshipType: 'x', startTime: '00:30:32.5' },
      }),
      null,
      'Interview'
    );
    expect(model.art.cueSeconds).toBe(1832.5);
  });

  it.each([
    ['no edge', undefined],
    ['an untimed edge', { relationshipId: 'r-1', relationshipType: 'x' }],
    ['a zero start', { relationshipId: 'r-1', relationshipType: 'x', startTime: 0 }],
    ['an unreadable start', { relationshipId: 'r-1', relationshipType: 'x', startTime: 'soon' }],
  ] as const)('carries no cue for %s — the poster plays from the top', (_label, edge) => {
    const model = entityCardModel(
      entity({
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
        ...(edge ? { primaryAssetEdge: edge } : {}),
      }),
      null,
      'Interview'
    );
    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
    expect(playableArtData(model.art, model.title, model.thumbnail)).not.toHaveProperty(
      'cueSeconds'
    );
  });

  it('a posterless video primary is still playable art, not a monogram', () => {
    const model = entityCardModel(
      entity({ thumbnailAssetType: 'video', primaryAssetId: 'a-9' }),
      null,
      'Episode'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
    expect(model.thumbnail).toBeNull();
  });

  it('a client-side binding thumbnail wins as an IMAGE, never armed', () => {
    // The presentation's thumbnailField resolves a curated image that differs
    // from the server-resolved one — arming a player would play a video behind
    // someone's chosen photo.
    const model = entityCardModel(
      entity({
        metadata: { 'sch-episode': { poster: '/media/thumb/t/curated.webp' } },
        thumbnail: '/media/thumb/t/a-9/320.webp',
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
      }),
      { thumbnailField: 'poster' },
      'Episode'
    );

    expect(model.thumbnail).toBe('/media/thumb/t/curated.webp');
    expect(model.art).toEqual({ kind: 'image', assetId: null });
  });

  it('an image primary asset is image art', () => {
    const model = entityCardModel(
      entity({
        thumbnail: '/media/thumb/t/a-1/320.webp',
        thumbnailAssetType: 'image',
        primaryAssetId: 'a-1',
      }),
      null,
      'Episode'
    );

    expect(model.art).toEqual({ kind: 'image', assetId: null });
  });

  it('a playable type without a primaryAssetId degrades to image — nothing to resolve', () => {
    const model = entityCardModel(
      entity({ thumbnail: '/media/thumb/x.webp', thumbnailAssetType: 'video' }),
      null,
      'Episode'
    );

    expect(model.art).toEqual({ kind: 'image', assetId: null });
  });

  it('no type at all is image art (the documented default)', () => {
    expect(entityCardModel(entity(), null, 'Episode').art).toEqual({
      kind: 'image',
      assetId: null,
    });
  });
});

describe('map art (entityCardCoordinates via entityCardModel)', () => {
  const PARIS = { lat: 48.8566, lon: 2.3522 };

  it('an imageless entity with a compiled geoPoint gets map art', () => {
    const model = entityCardModel(
      entity({ metadata: { 'sch-location': { coordinates: PARIS } } }),
      null,
      'Location'
    );

    // `extent: null` — this entity stores a point with no `mapView`, so the card
    // renders it at the point zoom rather than fitting a box.
    expect(model.art).toEqual({ kind: 'map', assetId: null, coordinates: PARIS, extent: null });
  });

  it('a photo BEATS the map — map art only ever replaces the monogram', () => {
    const model = entityCardModel(
      entity({
        metadata: { 'sch-location': { coordinates: PARIS } },
        thumbnail: '/media/thumb/t/a-1/320.webp',
        thumbnailAssetType: 'image',
        primaryAssetId: 'a-1',
      }),
      null,
      'Location'
    );

    expect(model.art.kind).toBe('image');
  });

  it('a playable primary BEATS the map too', () => {
    const model = entityCardModel(
      entity({
        metadata: { 'sch-location': { coordinates: PARIS } },
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
      }),
      null,
      'Location'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
  });

  it('the curator’s MAP choice in the key-art field makes the map win over the photos', () => {
    // The server, seeing `MAP_KEY_ART`, skipped the primary asset: no `thumbnail`, no
    // `thumbnailAssetType`. The client walks the Block's `thumbnailField` itself and
    // must read the same value as "no image" rather than hand it to an <img>.
    const presentation = { thumbnailField: 'keyArt' } as EntityTypePresentation;
    const model = entityCardModel(
      entity({
        metadata: { 'sch-location': { coordinates: PARIS, keyArt: MAP_KEY_ART } },
        primaryAssetId: 'a-photo',
      }),
      presentation,
      'Location'
    );

    expect(model.thumbnail).toBeNull();
    expect(model.art).toEqual({ kind: 'map', assetId: null, coordinates: PARIS, extent: null });
  });

  it('the MAP choice on an entity with no coordinates is an honest monogram, not a broken image', () => {
    const presentation = { thumbnailField: 'keyArt' } as EntityTypePresentation;
    const model = entityCardModel(
      entity({ metadata: { 'sch-location': { keyArt: MAP_KEY_ART } } }),
      presentation,
      'Location'
    );

    expect(model.thumbnail).toBeNull();
    expect(model.art).toEqual({ kind: 'image', assetId: null });
  });

  it('string coordinates parse; out-of-range and partial points do not', () => {
    const stringPoint = entityCardModel(
      entity({ metadata: { ns: { coordinates: { lat: '48.85', lon: '2.35' } } } }),
      null,
      'Location'
    );
    expect(stringPoint.art.kind).toBe('map');
    expect(stringPoint.art.coordinates).toEqual({ lat: 48.85, lon: 2.35 });

    for (const bad of [
      { lat: 91, lon: 0 }, // out of WGS-84 range
      { lat: 48.85 }, // "a stored geo value with only a latitude is not a point"
      { latitude: 48.85, longitude: 2.35 }, // the removed legacy spellings — not a point anywhere
    ]) {
      const model = entityCardModel(
        entity({ metadata: { ns: { coordinates: bad } } }),
        null,
        'Location'
      );
      expect(model.art.kind).toBe('image');
    }
  });

  it('no metadata at all stays a monogram-bound image', () => {
    expect(entityCardModel(entity(), null, 'Location').art.kind).toBe('image');
  });
});

describe('location cards default to the map over a linked asset', () => {
  const PARIS = { lat: 48.8566, lon: 2.3522 };
  const presentation = { thumbnailField: 'keyArt' } as EntityTypePresentation;
  const MAP = { kind: 'map', assetId: null, coordinates: PARIS, extent: null };

  function location(overrides: Partial<Entity> = {}): Entity {
    return entity({
      entityTypeId: 'location',
      metadata: { 'sch-system-entity-location': { coordinates: PARIS } },
      ...overrides,
    });
  }

  it('the map beats a linked photo, and the photo does not linger as the fallback', () => {
    const model = entityCardModel(
      location({
        thumbnail: '/media/thumb/t/a-1/320.webp',
        thumbnailAssetType: 'image',
        primaryAssetId: 'a-1',
      }),
      presentation,
      'Location'
    );

    expect(model.art).toEqual(MAP);
    expect(model.thumbnail).toBeNull();
  });

  it('the map beats a linked playable video', () => {
    const model = entityCardModel(
      location({ thumbnailAssetType: 'video', primaryAssetId: 'a-9' }),
      presentation,
      'Location'
    );

    expect(model.art).toEqual(MAP);
  });

  it('a manually picked key-art image beats the map', () => {
    const model = entityCardModel(
      location({
        metadata: {
          'sch-system-entity-location': { coordinates: PARIS, keyArt: '/media/picked.webp' },
        },
        thumbnail: '/media/picked.webp',
        primaryAssetId: 'a-1',
      }),
      presentation,
      'Location'
    );

    expect(model.art).toEqual({ kind: 'image', assetId: null });
    expect(model.thumbnail).toBe('/media/picked.webp');
  });

  it('server-resolved curated key art (untyped thumbnail, no metadata binding) beats the map', () => {
    // Search-mode shape: no key-art field in metadata, but the server pre-resolved the
    // curated value — an untyped thumbnail is key art, never the primary asset's.
    const model = entityCardModel(
      location({ thumbnail: '/media/picked.webp', primaryAssetId: 'a-1' }),
      presentation,
      'Location'
    );

    expect(model.art.kind).toBe('image');
    expect(model.thumbnail).toBe('/media/picked.webp');
  });

  it('a location with no valid point keeps its linked asset', () => {
    const model = entityCardModel(
      location({
        metadata: { 'sch-system-entity-location': { coordinates: { lat: 91, lon: 0 } } },
        thumbnailAssetType: 'video',
        primaryAssetId: 'a-9',
      }),
      presentation,
      'Location'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
  });

  it('a production location defaults to the map too', () => {
    // The production's record of a real place: its linked assets are plates and scout
    // photos shot there, which say less about which place this is than its own point.
    const model = entityCardModel(
      location({
        entityTypeId: 'production-location',
        metadata: { 'sch-system-entity-production-location': { coordinates: PARIS } },
        thumbnailAssetType: 'image',
        primaryAssetId: 'a-2',
      }),
      presentation,
      'Production Location'
    );

    expect(model.art).toEqual(MAP);
  });

  it('other types with a point still let the linked asset win', () => {
    const model = entityCardModel(
      location({ entityTypeId: 'event', thumbnailAssetType: 'video', primaryAssetId: 'a-9' }),
      presentation,
      'Event'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-9' });
  });
});

describe('entityCardPlace — the extent behind the card art', () => {
  const point = { lat: 38.89036, lon: -77.03196 };
  const extent = [-124.749, 24.5018, -66.9406, 49.3845];

  it('returns the extent stored beside the point in the SAME namespace', () => {
    const place = entityCardPlace(
      entity({ metadata: { ns: { coordinates: point, mapView: extent } } })
    );
    expect(place).toEqual({ coordinates: point, extent });
  });

  it('does not borrow an extent from a different namespace', () => {
    // `mapView` describes ITS namespace's place; fitting the map to a box from
    // elsewhere would frame a place the plotted point is not in.
    const place = entityCardPlace(
      entity({ metadata: { a: { coordinates: point }, b: { mapView: extent } } })
    );
    expect(place).toEqual({ coordinates: point, extent: null });
  });

  it('is null-extent for a top-level point, which has no owning namespace', () => {
    const place = entityCardPlace(entity({ metadata: { coordinates: point } }));
    expect(place).toEqual({ coordinates: point, extent: null });
  });

  it('drops a malformed extent', () => {
    const place = entityCardPlace(
      entity({ metadata: { ns: { coordinates: point, mapView: [1, 2] } } })
    );
    expect(place?.extent).toBeNull();
  });
});
