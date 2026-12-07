/**
 * The story page's `parts` and `proposals` renderers' model, the renderer
 * values in `rendererOf`, and the default headings of the story relationship sections.
 */
import { describe, expect, it } from 'vitest';

import type { RelationshipSectionRow } from '../../api';
import type { ViewSectionDefinition } from '../types';
import {
  defaultRelationshipHeadingKey,
  previewKindOfListRenderer,
  relationshipSectionHeading,
  rendererOf,
} from '../relationships/relationshipSectionModel';
import {
  dedupeProposals,
  proposalReason,
  proposalScorePercent,
  proposalSourceEntityId,
  storyPartOf,
  storyParts,
} from '../relationships/storySectionModel';

function row(
  id: string,
  metadata: Record<string, unknown>,
  counterpart: Partial<RelationshipSectionRow['counterpart']> = {},
  extra: Partial<RelationshipSectionRow> = {}
): RelationshipSectionRow {
  return {
    relationshipId: id,
    relationshipType: 'part-of-story',
    direction: 'incoming',
    counterpart: {
      entityId: `entity-${id}`,
      title: `Part ${id}`,
      entityTypeId: 'interview',
      tombstone: false,
      ...counterpart,
    },
    metadata,
    ...extra,
  };
}

function section(overrides: Partial<ViewSectionDefinition>): ViewSectionDefinition {
  return {
    id: 'parts',
    component: 'relationship-list',
    ...overrides,
  } as ViewSectionDefinition;
}

describe('storyParts', () => {
  it('sorts by startAt, then hourAssetId, then startTime, rows without startAt last', () => {
    const rows = [
      row('c', { startAt: '2026-11-23T18:20:00Z', hourAssetId: 'h1', startTime: 1200 }),
      row('none-2', { hourAssetId: 'h1', startTime: 50 }),
      row('a', { startAt: '2026-11-23T18:02:00Z', hourAssetId: 'h1', startTime: 120 }),
      row('none-1', { hourAssetId: 'h1', startTime: 10 }),
      row('b2', { startAt: '2026-11-23T18:10:00Z', hourAssetId: 'h2', startTime: 5 }),
      row('b1', { startAt: '2026-11-23T18:10:00Z', hourAssetId: 'h1', startTime: 600 }),
    ];
    expect(storyParts(rows).map((part) => part.row.relationshipId)).toEqual([
      'a',
      'b1',
      'b2',
      'c',
      'none-1',
      'none-2',
    ]);
  });

  it('reads the kind from partKind, else the counterpart type', () => {
    expect(storyPartOf(row('m', { partKind: 'monologue' })).kind).toBe('monologue');
    expect(storyPartOf(row('i', {})).kind).toBe('interview');
    expect(storyPartOf(row('x', {}, { entityTypeId: 'person' })).kind).toBeNull();
  });

  it('reads the span, parts and guest start off the edge', () => {
    const part = storyPartOf(
      row('g', {
        hourAssetId: 'hour-1',
        startTime: '00:02:42',
        endTime: '00:05:51',
        guestStartTime: '00:03:00',
        parts: [
          { startTime: '00:02:42', endTime: '00:04:00' },
          { startTime: '00:05:00', endTime: '00:05:51' },
        ],
      })
    );
    expect(part).toMatchObject({
      hourAssetId: 'hour-1',
      startSeconds: 162,
      endSeconds: 351,
      guestStartSeconds: 180,
      parts: [
        { startSeconds: 162, endSeconds: 240 },
        { startSeconds: 300, endSeconds: 351 },
      ],
    });
  });

  it('falls back to the counterpart asset and one span, without a guest outside the part', () => {
    const part = storyPartOf(
      row('f', { startTime: 10, endTime: 20, guestStartTime: 30 }, { thumbnailAssetId: 'hour-2' })
    );
    expect(part).toMatchObject({
      hourAssetId: 'hour-2',
      parts: [{ startSeconds: 10, endSeconds: 20 }],
      guestStartSeconds: null,
    });
  });
});

describe('proposals', () => {
  it('dedupes by counterpart, keeping the newest row', () => {
    const older = row(
      'r1',
      { proposedAt: '2026-11-23T18:00:00Z' },
      { entityId: 'story-b' },
      { relationshipType: 'possibly-same-story', direction: 'outgoing' }
    );
    const newer = row(
      'r2',
      { proposedAt: '2026-11-23T19:00:00Z' },
      { entityId: 'story-b' },
      { relationshipType: 'possibly-same-story', direction: 'incoming' }
    );
    const other = row('r3', {}, { entityId: 'story-c' }, { createdAt: '2026-11-23T17:00:00Z' });
    expect(dedupeProposals([older, other, newer]).map((r) => r.relationshipId)).toEqual([
      'r2',
      'r3',
    ]);
    expect(dedupeProposals([newer, older]).map((r) => r.relationshipId)).toEqual(['r2']);
  });

  it('reads the reason, unknown values as none', () => {
    expect(proposalReason(row('a', { reason: 'assignment_disagreement' }))).toBe(
      'ASSIGNMENT_DISAGREEMENT'
    );
    expect(proposalReason(row('b', { reason: 'cross_source' }))).toBe('CROSS_SOURCE');
    expect(proposalReason(row('c', { reason: 'something_else' }))).toBeNull();
    expect(proposalReason(row('d', {}))).toBeNull();
  });

  it('reads the score as a whole percentage', () => {
    expect(proposalScorePercent(row('a', { score: 0.834 }))).toBe(83);
    expect(proposalScorePercent(row('b', { score: '0.5' }))).toBe(50);
    expect(proposalScorePercent(row('c', { score: 72 }))).toBe(72);
    expect(proposalScorePercent(row('d', { score: -1 }))).toBeNull();
    expect(proposalScorePercent(row('e', { score: 500 }))).toBeNull();
    expect(proposalScorePercent(row('f', {}))).toBeNull();
  });

  it('deletes from the source side of the edge', () => {
    expect(proposalSourceEntityId(row('a', {}, { entityId: 'story-b' }), 'story-a')).toBe(
      'story-b'
    );
    expect(
      proposalSourceEntityId(
        row('b', {}, { entityId: 'story-b' }, { direction: 'outgoing' }),
        'story-a'
      )
    ).toBe('story-a');
  });
});

describe('the parts and proposals renderers', () => {
  it('are renderer values of their own', () => {
    const parts = section({
      relationshipProfile: { relationshipType: 'part-of-story', renderer: 'parts' },
    });
    const proposals = section({
      relationshipProfile: { relationshipType: 'possibly-same-story', renderer: 'proposals' },
    });
    expect(rendererOf(parts)).toBe('parts');
    expect(rendererOf(proposals)).toBe('proposals');
    expect(previewKindOfListRenderer('parts')).toBe('parts');
    expect(previewKindOfListRenderer('proposals')).toBe('proposals');
  });
});

describe('default headings', () => {
  const t = (key: string) => `t:${key}`;

  it.each([
    ['part-of-story', ['interview', 'monologue'], 'RELATIONSHIP_HEADINGS.PARTS'],
    ['part-of-story', ['story'], 'RELATIONSHIP_HEADINGS.STORY'],
    ['has-key-entity', ['person'], 'RELATIONSHIP_HEADINGS.PEOPLE'],
    ['has-key-entity', ['organization'], 'RELATIONSHIP_HEADINGS.ORGANIZATIONS'],
    ['has-key-entity', ['topic'], 'RELATIONSHIP_HEADINGS.TOPICS'],
    ['has-key-entity', ['location'], 'RELATIONSHIP_HEADINGS.PLACES'],
    ['possibly-same-story', ['story'], 'RELATIONSHIP_HEADINGS.POSSIBLY_SAME'],
    ['contains-story', ['asset'], 'RELATIONSHIP_HEADINGS.STORIES'],
  ])('%s over %j reads %s', (relationshipType, counterpartTypes, key) => {
    const s = section({ relationshipProfile: { relationshipType, counterpartTypes } });
    expect(defaultRelationshipHeadingKey(s)).toBe(key);
    expect(relationshipSectionHeading(s, t, 'Untitled')).toBe(`t:${key}`);
  });

  it("keeps the section's own label", () => {
    const s = section({
      label: 'Who',
      relationshipProfile: { relationshipType: 'has-key-entity', counterpartTypes: ['person'] },
    });
    expect(defaultRelationshipHeadingKey(s)).toBeNull();
    expect(relationshipSectionHeading(s, t, 'Untitled')).toBe('Who');
  });

  it('has no default for mixed key entity types or other relationship types', () => {
    expect(
      defaultRelationshipHeadingKey(
        section({
          relationshipProfile: {
            relationshipType: 'has-key-entity',
            counterpartTypes: ['person', 'topic'],
          },
        })
      )
    ).toBeNull();
    expect(
      relationshipSectionHeading(
        section({ relationshipProfile: { relationshipType: 'mentions' } }),
        t,
        'Untitled'
      )
    ).toBe('Untitled');
  });

  it('applies to relationship-list sections only', () => {
    expect(
      defaultRelationshipHeadingKey(
        section({
          component: 'relationship-table',
          relationshipProfile: { relationshipType: 'part-of-story' },
        })
      )
    ).toBeNull();
  });
});
