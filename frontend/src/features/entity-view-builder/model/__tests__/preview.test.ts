/**
 * The preview model: which body, which sample, how dense.
 *
 * The rows that matter are the ones about HONESTY of the inputs.
 *
 * The preview bans fabricated data, so a preview's whole value rests on the sample being real
 * and the ranking being informative. A ranking built on a field the backend never
 * increments would be neither — it would be a confident ordering with no information in
 * it — so the `assetCount` row below is the most important one in this file.
 *
 * And "which body" is a two-answer question with a third state: a view that has never been
 * published has no published version to compare against, and the difference between "no
 * body" and "no such mode" is what stops the surface rendering a blank page.
 */
import { describe, expect, it } from 'vitest';
import type { Entity } from '@/features/entities/types';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import type { ViewRecord } from '../../api/drafts';
import {
  canPreviewPublished,
  previewTargetFor,
  rankSamples,
  resolveSample,
  sampleDensity,
} from '../preview';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'e-1',
    entityTypeId: 'person',
    name: 'Ada',
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '',
    createdBy: '',
    updatedAt: '',
    updatedBy: '',
    ...overrides,
  } as Entity;
}

const body = (id: string): ViewDefinitionBody =>
  ({
    schemaVersion: '1',
    entityTypeId: 'person',
    sections: [{ id, component: 'field-group' }],
  }) as ViewDefinitionBody;

function record(overrides: Partial<ViewRecord> = {}): ViewRecord {
  return overrides;
}

describe('previewTargetFor', () => {
  it('previews the WORKING body for draft, not the stored draft', () => {
    /*
      The point of the surface: an author previews what is on their canvas, including edits
      they have not saved. Reading `record.draft.definition` would answer a question nobody
      asked — "what did my last save look like" — and would make the preview stale the
      moment it was most useful.
    */
    const working = body('unsaved');
    const stored = { definition: body('stored') } as ViewRecord['draft'];
    const target = previewTargetFor('draft', working, record({ draft: stored }));
    expect(target.body).toBe(working);
    expect(target.unavailable).toBeNull();
  });

  it('previews the ACTIVE body for published, with its version', () => {
    const active = { definition: body('live'), version: 4 } as ViewRecord['active'];
    const target = previewTargetFor('published', body('unsaved'), record({ active }));
    expect(target.body).toEqual(body('live'));
    expect(target.version).toBe(4);
    expect(target.unavailable).toBeNull();
  });

  it('says NEVER PUBLISHED rather than handing back an empty body', () => {
    // The difference between "no body" and "no such mode" is what stops the surface
    // rendering a blank page and calling it a preview.
    const target = previewTargetFor('published', body('unsaved'), record({ draft: null }));
    expect(target.body).toBeNull();
    expect(target.unavailable).toBe('never-published');
  });

  it('says NO DRAFT when there is nothing on the canvas yet', () => {
    const target = previewTargetFor('draft', null, record());
    expect(target.body).toBeNull();
    expect(target.unavailable).toBe('no-draft');
  });

  it('reports whether the published comparison is offerable at all', () => {
    expect(canPreviewPublished(record())).toBe(false);
    expect(canPreviewPublished(record({ draft: { definition: body('d') } as never }))).toBe(false);
    expect(canPreviewPublished(record({ active: { definition: body('a') } as never }))).toBe(true);
  });
});

describe('sampleDensity — built only from fields that carry information', () => {
  it('IGNORES assetCount, because nothing in the backend ever increments it', () => {
    /*
      The list row carries `assetCount` and it is always 0: `create_entity.py` sets it to
      zero, the API model reads it, the indexer copies it, and no writer anywhere adds to
      it. Ranking on it would have produced a confident ordering with no information in it,
      and an author trusting a chip that said "12 assets" would have been trusting a
      literal constant. Real asset counts live on the per-entity context summary, which is
      one request per candidate and therefore not a list-ranking input.
    */
    const many = sampleDensity(entity({ assetCount: 9999 }));
    const none = sampleDensity(entity({ assetCount: 0 }));
    expect(many.score).toBe(none.score);
    expect(many).toEqual(none);
  });

  it('counts relationships, which ARE maintained atomically', () => {
    expect(sampleDensity(entity({ relationshipCount: 4 })).relationships).toBe(4);
  });

  it('counts namespace payloads only, not loose scalars', () => {
    // A loose scalar on the mirror is not a section's worth of content, and counting it
    // would rank a mostly-empty entity above a governed one.
    const density = sampleDensity(
      entity({ metadata: { 'sch-person': { role: 'x' }, loose: 'value', arr: [1, 2] } })
    );
    expect(density.metadataNamespaces).toBe(1);
  });

  it('reads a blank thumbnail as no thumbnail', () => {
    expect(sampleDensity(entity({ thumbnail: '   ' })).hasThumbnail).toBe(false);
    expect(sampleDensity(entity({ thumbnail: 'https://x/y.jpg' })).hasThumbnail).toBe(true);
  });

  it('survives a non-numeric relationship count without scoring NaN', () => {
    // The list row is defensive-defaulted upstream, but a NaN score would silently sort
    // every entity to one end and the picker would look broken for no visible reason.
    const density = sampleDensity(entity({ relationshipCount: Number.NaN }));
    expect(density.relationships).toBe(0);
    expect(Number.isFinite(density.score)).toBe(true);
  });

  it('weights an edge above a namespace above key art', () => {
    const edge = sampleDensity(entity({ relationshipCount: 1 })).score;
    const ns = sampleDensity(entity({ metadata: { a: {} } })).score;
    const art = sampleDensity(entity({ thumbnail: 'x' })).score;
    expect(edge).toBeGreaterThan(ns);
    expect(ns).toBeGreaterThan(art);
    expect(art).toBeGreaterThan(0);
  });
});

describe('rankSamples', () => {
  it('puts the densest first — the picker is a route TO a useful sample', () => {
    const options = rankSamples([
      entity({ id: 'thin', name: 'Thin' }),
      entity({ id: 'thick', name: 'Thick', relationshipCount: 9 }),
      entity({ id: 'some', name: 'Some', metadata: { ns: {} } }),
    ]);
    expect(options.map((o) => o.entity.id)).toEqual(['thick', 'some', 'thin']);
  });

  it('breaks ties by NAME, so equal entities do not reshuffle between renders', () => {
    // Name rather than id because the author reads names; an id tiebreak would look random
    // to them while being perfectly stable.
    const options = rankSamples([
      entity({ id: 'z', name: 'Bea' }),
      entity({ id: 'a', name: 'Ada' }),
    ]);
    expect(options.map((o) => o.entity.name)).toEqual(['Ada', 'Bea']);
  });

  it('drops an entity with no id, and tolerates no list at all', () => {
    expect(rankSamples([entity({ id: '' })])).toEqual([]);
    expect(rankSamples(undefined)).toEqual([]);
  });

  it('drops a row whose id is MISSING, not only one whose id is blank', () => {
    /*
      The type forbids these; an unvalidated list response does not. `useEntities` maps rows
      out of a raw envelope with no per-row schema, so a row without `id` arrives as an
      `Entity` whose id is `undefined` and reaches this filter intact — and `id !== ''` lets
      it straight through. An option with no id previews NOTHING: `useEntity` and
      `useContextSummary` both treat a falsy id as "do not fetch", so the sample would be
      named in the banner and be blank on screen.
    */
    const malformed = [
      { ...entity(), id: undefined },
      { ...entity(), id: null },
      // The whitespace case is deliberately NOT filtered: an id is opaque, and trimming one
      // would be inventing a normalisation the server does not perform.
      entity({ id: 'ok' }),
    ] as unknown as Entity[];
    expect(rankSamples(malformed).map((o) => o.entity.id)).toEqual(['ok']);
  });
});

describe('resolveSample', () => {
  const options = rankSamples([
    entity({ id: 'thick', relationshipCount: 5, name: 'Thick' }),
    entity({ id: 'thin', name: 'Thin' }),
  ]);

  it('honours the author choice', () => {
    expect(resolveSample('thin', options)?.entity.id).toBe('thin');
  });

  it('falls back to the DENSEST when nothing is chosen', () => {
    expect(resolveSample(null, options)?.entity.id).toBe('thick');
  });

  it('falls back when the chosen sample is no longer in the list', () => {
    /*
      The list is filtered and searched, so a chosen sample can leave it. Leaving the
      preview pointed at an entity the picker no longer offers is how a preview comes to
      show one entity while the control names another.
    */
    expect(resolveSample('gone', options)?.entity.id).toBe('thick');
  });

  it('is null when there is nothing to preview against', () => {
    expect(resolveSample('thick', [])).toBeNull();
  });
});
