/**
 * Header binding resolution — the precedence table, the composite
 * subtitle, and the monogram, as pure functions.
 *
 * Unit rather than integration on purpose: every row here is a decision about which
 * of several candidate sources wins, and a rendered assertion would only tell us
 * that *something* appeared. `header.test.tsx` covers the rendering.
 */

import { describe, expect, it } from 'vitest';
import {
  DEFAULT_KEY_ART_ASPECT,
  SUBTITLE_SEPARATOR,
  displayHeaderValue,
  entityMonogram,
  entityStateChips,
  isBreadcrumbEnabled,
  keyArtAspectClass,
  keyArtIsMap,
  resolveBinding,
  resolveBoundBadges,
  resolveSubtitle,
  resolveThumbnail,
  resolveTitle,
} from '../headerBindings';
import { MAP_KEY_ART } from '../../model/keyArt';
import type { Entity } from '../../types';
import type { EntityTypePresentation } from '../../api';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'ent-1',
    entityTypeId: 'person',
    name: 'Ada Lovelace',
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '',
    createdBy: '',
    updatedAt: '',
    updatedBy: '',
    ...overrides,
  };
}

const BLOCK: EntityTypePresentation = {
  titleField: 'blockTitle',
  subtitleField: 'blockSubtitle',
  thumbnailField: 'blockThumb',
};

describe('resolveBinding', () => {
  it('reads a top-level Entity field before metadata of the same name', () => {
    const subject = entity({ name: 'Top level', metadata: { name: 'From metadata' } });
    expect(resolveBinding(subject, 'name')).toBe('Top level');
  });

  it('falls through to metadata for a path with no top-level field', () => {
    expect(resolveBinding(entity({ metadata: { role: 'Director' } }), 'role')).toBe('Director');
  });

  it('coerces finite numbers and booleans for display', () => {
    const subject = entity({ metadata: { year: 1984, retired: false, rate: 0 } });
    expect(resolveBinding(subject, 'year')).toBe('1984');
    expect(resolveBinding(subject, 'retired')).toBe('false');
    // A real zero is a value, not a miss — `!value` would have dropped it.
    expect(resolveBinding(subject, 'rate')).toBe('0');
  });

  /**
   * `metadata` is `Record<string, unknown>`, so a schema field can hold an object
   * or an array. `String(value)` would put `[object Object]` in the page title,
   * which is worse than showing nothing.
   */
  it('treats non-primitive and empty values as ABSENT, never as text', () => {
    const subject = entity({
      metadata: {
        nested: { a: 1 },
        list: [1, 2],
        blank: '   ',
        nothing: null,
        notANumber: Number.NaN,
      },
    });
    for (const path of ['nested', 'list', 'blank', 'nothing', 'notANumber', 'absent']) {
      expect(resolveBinding(subject, path), path).toBeNull();
    }
  });

  it('returns null rather than throwing for a missing entity or an empty path', () => {
    expect(resolveBinding(undefined, 'name')).toBeNull();
    expect(resolveBinding(entity(), '')).toBeNull();
    expect(resolveBinding(entity(), undefined)).toBeNull();
  });

  /**
   * Namespace-QUALIFIED resolution.
   *
   * The entity row's mirror is namespace-keyed (`metadata[namespace] = {field:
   * value}`), and the backend read-plane's `resolve_binding` has always resolved
   * into it two ways: a dotted `namespace.field` pointer, and a scan of the
   * namespace sub-dicts by bare field name. The frontend did top-level then flat
   * only, which is why the key-art write originally reached for a flat body — the
   * one shape both resolvers agreed on. These two arms make the frontend match, so a
   * governed field is readable where it actually lives.
   */
  it('resolves a dotted namespace.field pointer into the namespace payload', () => {
    const subject = entity({
      metadata: { 'sch-person': { headshot: '/media/thumb/a.jpg', year: 1815 } },
    });
    expect(resolveBinding(subject, 'sch-person.headshot')).toBe('/media/thumb/a.jpg');
    expect(resolveBinding(subject, 'sch-person.year')).toBe('1815');
    // A dotted pointer at a namespace that exists but a field that does not is a
    // miss, not the namespace object stringified.
    expect(resolveBinding(subject, 'sch-person.absent')).toBeNull();
    expect(resolveBinding(subject, 'sch-nope.headshot')).toBeNull();
  });

  it('scans the namespace payloads for a bare field name, in sorted namespace order', () => {
    const subject = entity({
      metadata: {
        // Insertion order deliberately the REVERSE of sorted order, so a scan that
        // walked `Object.keys` verbatim would answer 'from-rights'.
        'sch-rights': { poster: 'from-rights' },
        'sch-episode': { poster: 'from-episode' },
      },
    });
    // Sorted, exactly like the backend's `for namespace in sorted(metadata)`, so two
    // namespaces carrying the same field name resolve the same way in both planes.
    expect(resolveBinding(subject, 'poster')).toBe('from-episode');
  });

  /**
   * The two new arms are APPENDED, so they can only turn a miss into a hit. Nothing
   * that resolved before resolves differently now — which is what makes this a safe
   * extension of a precedence table three other stories already depend on.
   */
  it('never lets a namespace payload outrank a top-level field or a flat metadata value', () => {
    const topLevel = entity({
      name: 'Top level',
      metadata: { 'sch-person': { name: 'From namespace' } },
    });
    expect(resolveBinding(topLevel, 'name')).toBe('Top level');

    const flat = entity({
      metadata: { role: 'Flat value', 'sch-person': { role: 'From namespace' } },
    });
    expect(resolveBinding(flat, 'role')).toBe('Flat value');

    // A non-primitive FLAT value stays absent rather than falling through to the
    // scan: arm 2 hit, and its answer is "cannot be rendered".
    const objectFlat = entity({ metadata: { role: { a: 1 } } });
    expect(resolveBinding(objectFlat, 'role')).toBeNull();
  });

  it('does not mistake an array-valued namespace for a field map', () => {
    const subject = entity({ metadata: { 'sch-person': [{ poster: 'nope' }] } });
    expect(resolveBinding(subject, 'poster')).toBeNull();
    expect(resolveBinding(subject, 'sch-person.poster')).toBeNull();
  });
});

describe('title precedence', () => {
  const subject = entity({
    name: 'Ada Lovelace',
    metadata: { headerTitle: 'From header binding', blockTitle: 'From block' },
  });

  it('prefers header.titleBinding over every other source', () => {
    expect(resolveTitle(subject, { titleBinding: 'headerTitle' }, BLOCK, 'Person')).toBe(
      'From header binding'
    );
  });

  it('falls back to the Presentation Block pointer when no header binding is authored', () => {
    expect(resolveTitle(subject, {}, BLOCK, 'Person')).toBe('From block');
  });

  it('falls back to entity.name when the block resolves to nothing', () => {
    // A block with no title pointer at all…
    expect(resolveTitle(subject, {}, {}, 'Person')).toBe('Ada Lovelace');
    // …and a block pointing at a field the entity does not carry: a MISS, not a value.
    expect(resolveTitle(subject, {}, { titleField: 'nope' }, 'Person')).toBe('Ada Lovelace');
  });

  /** The "a type with no Block falls back to type-name identity". */
  it('falls back to the type label when there is no binding, no block and no name', () => {
    expect(resolveTitle(entity({ name: '' }), undefined, null, 'Person')).toBe('Person');
  });

  it('skips a header binding that misses and takes the next source', () => {
    expect(resolveTitle(subject, { titleBinding: 'nope' }, BLOCK, 'Person')).toBe('From block');
  });
});

describe('composite subtitle', () => {
  const subject = entity({
    metadata: { role: 'Director', craft: 'Writer', born: 1984, blockSubtitle: 'From block' },
  });

  it('joins ordered bindings with the fixed separator, order preserved', () => {
    expect(resolveSubtitle(subject, { subtitleBindings: ['role', 'craft', 'born'] }, null)).toBe(
      `Director${SUBTITLE_SEPARATOR}Writer${SUBTITLE_SEPARATOR}1984`
    );
  });

  it('reverses to the definition order it was given, not to a sorted one', () => {
    expect(resolveSubtitle(subject, { subtitleBindings: ['born', 'role'] }, null)).toBe(
      `1984${SUBTITLE_SEPARATOR}Director`
    );
  });

  /** The dangling-separator bug, pinned as a value rather than described. */
  it('leaves no dangling separator when a MIDDLE binding misses', () => {
    const composed = resolveSubtitle(
      subject,
      { subtitleBindings: ['role', 'missing', 'craft'] },
      null
    );
    expect(composed).toBe(`Director${SUBTITLE_SEPARATOR}Writer`);
    expect(composed).not.toContain('· ·');
    expect(composed).not.toContain('undefined');
  });

  it('drops a LEADING and a TRAILING miss without a leading or trailing separator', () => {
    const composed = resolveSubtitle(
      subject,
      { subtitleBindings: ['missing', 'role', 'alsoMissing'] },
      null
    );
    expect(composed).toBe('Director');
    expect(composed?.startsWith(SUBTITLE_SEPARATOR)).toBe(false);
    expect(composed?.endsWith(SUBTITLE_SEPARATOR)).toBe(false);
  });

  it('returns null — not an empty string — when EVERY binding misses', () => {
    expect(resolveSubtitle(subject, { subtitleBindings: ['a', 'b'] }, null)).toBeNull();
  });

  it('seeds from the Presentation Block when the definition authors no bindings', () => {
    expect(resolveSubtitle(subject, {}, BLOCK)).toBe('From block');
    expect(resolveSubtitle(subject, { subtitleBindings: [] }, BLOCK)).toBe('From block');
  });

  /**
   * The authored list REPLACES the seed. DESIGN: the Block stays single-field and
   * the view extends it, pre-seeded with the Block's `subtitleField` as its first
   * element — so the seed reappearing behind a curated list would be a duplicate
   * the author cannot remove.
   */
  it('does not append the block seed to an authored list', () => {
    const composed = resolveSubtitle(subject, { subtitleBindings: ['role'] }, BLOCK);
    expect(composed).toBe('Director');
    expect(composed).not.toContain('From block');
  });

  it('returns null when there is neither a binding list nor a block pointer', () => {
    expect(resolveSubtitle(subject, {}, null)).toBeNull();
    expect(resolveSubtitle(subject, undefined, {})).toBeNull();
  });
});

describe('thumbnail precedence', () => {
  const subject = entity({
    thumbnail: 'https://cdn/entity-own.jpg',
    metadata: { headerThumb: 'https://cdn/header.jpg', blockThumb: 'https://cdn/block.jpg' },
  });

  it('prefers the header binding, then the block pointer, then the entity field', () => {
    expect(resolveThumbnail(subject, { thumbnailBinding: 'headerThumb' }, BLOCK)).toBe(
      'https://cdn/header.jpg'
    );
    expect(resolveThumbnail(subject, {}, BLOCK)).toBe('https://cdn/block.jpg');
    expect(resolveThumbnail(subject, {}, null)).toBe('https://cdn/entity-own.jpg');
  });

  /**
   * The documented default. `EntityDetailResponse` emits no thumbnail at all, so
   * `entity.thumbnail` is a miss on every real page today and the monogram is what
   * renders — recorded as a value here rather than only in prose.
   */
  it('returns null (→ monogram) when nothing resolves, which is today the normal case', () => {
    expect(resolveThumbnail(entity(), {}, null)).toBeNull();
    expect(
      resolveThumbnail(entity(), { thumbnailBinding: 'nope' }, { thumbnailField: 'nope' })
    ).toBeNull();
  });

  /**
   * The one key-art value that is not an image. It must be a MISS here — the value
   * would otherwise be handed to an `<img src>` — and it must stop the chain rather
   * than fall through: the entity below carries a server thumbnail and the choice
   * still resolves to nothing, because the server nulls its own field for this value
   * and the client must not reach past the curator's choice to some other image.
   */
  it('reads the MAP choice as null, and keyArtIsMap reports it', () => {
    const located = entity({
      thumbnail: 'https://cdn/should-not-be-reached.jpg',
      metadata: { blockThumb: MAP_KEY_ART },
    });
    expect(resolveThumbnail(located, {}, BLOCK)).toBeNull();
    expect(keyArtIsMap(located, {}, BLOCK)).toBe(true);
    // A header binding pointing at the map value behaves the same way.
    expect(
      resolveThumbnail(
        entity({ metadata: { hdr: MAP_KEY_ART } }),
        { thumbnailBinding: 'hdr' },
        BLOCK
      )
    ).toBeNull();
    expect(
      keyArtIsMap(entity({ metadata: { hdr: MAP_KEY_ART } }), { thumbnailBinding: 'hdr' }, BLOCK)
    ).toBe(true);
  });

  it('keyArtIsMap is false for an image, for nothing, and never reads the server thumbnail', () => {
    expect(keyArtIsMap(subject, {}, BLOCK)).toBe(false);
    expect(keyArtIsMap(entity(), {}, null)).toBe(false);
    // The server has already nulled `thumbnail` for this value; if it ever leaked,
    // that is not the curator's pointer and must not read as the choice.
    expect(keyArtIsMap(entity({ thumbnail: MAP_KEY_ART }), {}, null)).toBe(false);
  });
});

describe('badges are two sources', () => {
  it('resolves badgeBindings in order and drops the misses', () => {
    const subject = entity({ metadata: { rights: 'Cleared', rating: 'PG' } });
    expect(resolveBoundBadges(subject, { badgeBindings: ['rights', 'missing', 'rating'] })).toEqual(
      [
        { id: 'rights', text: 'Cleared', kind: 'bound' },
        { id: 'rating', text: 'PG', kind: 'bound' },
      ]
    );
  });

  it('resolves to an empty list when nothing is bound', () => {
    expect(resolveBoundBadges(entity(), {})).toEqual([]);
    expect(resolveBoundBadges(entity(), undefined)).toEqual([]);
  });

  /**
   * The state chips have NO binding channel — they are top-level `Entity` fields.
   * This is the half a later story reading the header as fully data-driven would
   * delete.
   */
  it('derives the state chips from top-level Entity fields, not from bindings', () => {
    expect(
      entityStateChips(entity({ status: 'deprecated', origin: 'workflow', confidence: 0.82 }))
    ).toEqual({ status: 'deprecated', origin: 'workflow', confidence: 0.82 });
  });

  it('renders no status chip for an active entity — the unremarkable case', () => {
    expect(entityStateChips(entity({ status: 'active' })).status).toBeNull();
    expect(entityStateChips(entity({ status: 'inactive' })).status).toBe('inactive');
  });

  it('treats a non-finite confidence as absent', () => {
    expect(entityStateChips(entity({ confidence: Number.NaN })).confidence).toBeNull();
    // A real zero-confidence entity keeps its chip.
    expect(entityStateChips(entity({ confidence: 0 })).confidence).toBe(0);
  });

  it('reports every chip absent for an undefined entity', () => {
    expect(entityStateChips(undefined)).toEqual({
      status: null,
      origin: null,
      confidence: null,
    });
  });
});

describe('entity monogram', () => {
  it('takes first + last initials from a multi-word name', () => {
    expect(entityMonogram('Maya Chen', 'Person')).toBe('MC');
    expect(entityMonogram('Jean Luc Picard', 'Person')).toBe('JP');
  });

  it('takes the first two characters of a single-word name', () => {
    expect(entityMonogram('Ada', 'Person')).toBe('AD');
  });

  /**
   * The reason this is not `shared/utils/initials.getInitials`: that helper's
   * fallback chain ends at `'?'` via an EMAIL argument, which an entity does not
   * have. Falling back to the type label keeps the monogram meaningful.
   */
  it('falls back to the type label rather than a question mark', () => {
    expect(entityMonogram('', 'Location')).toBe('LO');
    expect(entityMonogram(null, 'Sound Stage')).toBe('SS');
    expect(entityMonogram(undefined, 'Location')).toBe('LO');
  });

  it('skips punctuation instead of rendering it as an initial', () => {
    expect(entityMonogram('«Le Mans»', 'Location')).toBe('LM');
    expect(entityMonogram('los-angeles', 'Location')).toBe('LA');
  });

  it('returns an empty string when neither source has a usable character', () => {
    expect(entityMonogram('###', '')).toBe('');
  });
});

describe('key art aspect', () => {
  it('defaults to 16/10 when the definition authors none', () => {
    expect(DEFAULT_KEY_ART_ASPECT).toBe('16:10');
    expect(keyArtAspectClass(undefined)).toBe('aspect-[16/10]');
    expect(keyArtAspectClass({})).toBe('aspect-[16/10]');
  });

  it('reads every preset the contract allows, including the Person 4:5 portrait', () => {
    expect(keyArtAspectClass({ aspect: '4:5' })).toBe('aspect-[4/5]');
    expect(keyArtAspectClass({ aspect: '16:9' })).toBe('aspect-[16/9]');
    expect(keyArtAspectClass({ aspect: '2:3' })).toBe('aspect-[2/3]');
  });
});

describe('breadcrumb toggle', () => {
  /**
   * `default: true` in the contract is a JSON-Schema ANNOTATION that nothing in
   * this stack applies, so an omitted flag arrives `undefined` — the same trap
   * `resolveArrangement` documents. Only an explicit `false` turns it off.
   */
  it('defaults ON in code, because the schema default is never applied', () => {
    expect(isBreadcrumbEnabled(undefined)).toBe(true);
    expect(isBreadcrumbEnabled({})).toBe(true);
    expect(isBreadcrumbEnabled({ breadcrumb: true })).toBe(true);
    expect(isBreadcrumbEnabled({ breadcrumb: false })).toBe(false);
  });
});

describe('analysis status is stated once', () => {
  const live = entity({
    entityTypeId: 'story',
    metadata: { analysisStatus: 'final', startAt: '2026-12-11T19:00:00.161Z', edition: 'final' },
  });

  it('drops a subtitle part that restates the status badge', () => {
    expect(resolveSubtitle(live, { subtitleBindings: ['analysisStatus', 'edition'] }, null)).toBe(
      'final'
    );
  });

  it('renders no subtitle when the status was its only part', () => {
    expect(resolveSubtitle(live, { subtitleBindings: ['analysisStatus'] }, null)).toBeNull();
    expect(
      resolveSubtitle(live, undefined, { titleField: 'name', subtitleField: 'analysisStatus' })
    ).toBeNull();
  });

  it('drops a bound badge that restates the status badge', () => {
    expect(resolveBoundBadges(live, { badgeBindings: ['analysisStatus', 'edition'] })).toEqual([
      { id: 'edition', text: 'final', kind: 'bound' },
    ]);
  });

  it('keeps the binding on an entity that has no status badge to restate', () => {
    const other = entity({ metadata: { analysisStatus: 'queued' } });
    expect(resolveSubtitle(other, { subtitleBindings: ['analysisStatus'] }, null)).toBe('queued');
  });
});

describe('displayHeaderValue', () => {
  it('makes a machine timestamp readable', () => {
    const shown = displayHeaderValue('2026-12-11T19:00:00.161Z');
    expect(shown).not.toContain('T19:00:00.161Z');
    expect(shown).toContain('2026');
  });

  it('shows a day widened to midnight UTC as that calendar day', () => {
    expect(displayHeaderValue('2026-09-19T00:00:00Z')).toBe('Sep 19, 2026');
  });

  it.each(['Director', '1984', '2026-09-19', 'T-1000', '2026-12-11 19:00'])(
    'leaves %s as entered',
    (value) => {
      expect(displayHeaderValue(value)).toBe(value);
    }
  );

  it('is applied to subtitle parts only when the caller asks', () => {
    const subject = entity({ metadata: { startAt: '2026-12-11T19:00:00.161Z' } });
    const header = { subtitleBindings: ['startAt'] };
    expect(resolveSubtitle(subject, header, null)).toBe('2026-12-11T19:00:00.161Z');
    expect(resolveSubtitle(subject, header, null, displayHeaderValue)).not.toContain('T19:00');
  });
});
