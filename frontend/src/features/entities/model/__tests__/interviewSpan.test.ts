/**
 * `interviewSpanOf` — where an interview sits in its programme hour — and the asset
 * route search that opens it (`interviewLinkSearch`).
 */
import { describe, expect, it } from 'vitest';
import type { Entity } from '../../types';
import { interviewLinkSearch, interviewSpanOf, spanLinkSearch } from '../interviewSpan';

type SpanSource = Pick<Entity, 'entityTypeId' | 'metadata' | 'primaryAssetId' | 'primaryAssetEdge'>;

const edge = (startTime?: string | number | null, endTime?: string | number | null) => ({
  relationshipId: 'rel-1',
  relationshipType: 'contains-interview',
  startTime,
  endTime,
});

const interview = (overrides: Partial<SpanSource> = {}): SpanSource => ({
  entityTypeId: 'interview',
  metadata: {},
  primaryAssetId: 'hour-1',
  primaryAssetEdge: edge('00:02:42.5', '00:05:51.25'),
  ...overrides,
});

describe('interviewSpanOf', () => {
  it('is null for an entity that is not an interview', () => {
    expect(
      interviewSpanOf({
        entityTypeId: 'person',
        metadata: {},
        primaryAssetId: 'hour-1',
        primaryAssetEdge: { ...edge(10, 20), relationshipType: 'appears-in' },
      })
    ).toBeNull();
  });

  it('counts an entity behind a contains-interview edge as an interview', () => {
    const span = interviewSpanOf(interview({ entityTypeId: 'segment' }));
    expect(span?.startSeconds).toBe(162.5);
  });

  it('is null without an asset', () => {
    expect(interviewSpanOf(interview({ primaryAssetId: undefined }))).toBeNull();
  });

  it('is null without a start', () => {
    expect(interviewSpanOf(interview({ primaryAssetEdge: edge(null, null) }))).toBeNull();
  });

  it("reads the edge's start and end first", () => {
    const span = interviewSpanOf(
      interview({ metadata: { startTime: '00:00:10', endTime: '00:00:20' } })
    );
    expect(span).toMatchObject({ assetId: 'hour-1', startSeconds: 162.5, endSeconds: 351.25 });
  });

  it('falls back to the metadata start, end and hour asset', () => {
    const span = interviewSpanOf(
      interview({
        primaryAssetEdge: undefined,
        metadata: { hourAssetId: 'hour-2', startTime: '00:01:00', endTime: '00:02:00' },
      })
    );
    expect(span).toMatchObject({ assetId: 'hour-2', startSeconds: 60, endSeconds: 120 });
  });

  it('reads the metadata inside a namespace document too', () => {
    const span = interviewSpanOf(
      interview({
        primaryAssetEdge: undefined,
        primaryAssetId: undefined,
        metadata: {
          interview: { hourAssetId: 'hour-3', startTime: '00:01:00', endTime: '00:02:00' },
        },
      })
    );
    expect(span).toMatchObject({ assetId: 'hour-3', startSeconds: 60, endSeconds: 120 });
  });

  it('drops an end at or before the start, and then has no parts', () => {
    const span = interviewSpanOf(interview({ primaryAssetEdge: edge(100, 100) }));
    expect(span).toMatchObject({ startSeconds: 100, endSeconds: null, parts: [], breaks: [] });
  });

  it('has one part equal to the span when no break cut it', () => {
    const span = interviewSpanOf(interview());
    expect(span?.parts).toEqual([{ startSeconds: 162.5, endSeconds: 351.25 }]);
    expect(span?.breaks).toEqual([]);
  });

  it('reads the parts and breaks of a joined interview, dropping malformed spans', () => {
    const span = interviewSpanOf(
      interview({
        metadata: {
          interview: {
            parts: [
              { startTime: '00:02:42.5', endTime: '00:04:00' },
              { startTime: 'soon', endTime: '00:05:00' },
              { startTime: '00:05:00', endTime: '00:04:30' },
              { startTime: '00:05:00', endTime: '00:05:51.25' },
            ],
            breaks: [{ startTime: '00:04:00', endTime: '00:05:00' }],
          },
        },
      })
    );
    expect(span?.parts).toEqual([
      { startSeconds: 162.5, endSeconds: 240 },
      { startSeconds: 300, endSeconds: 351.25 },
    ]);
    expect(span?.breaks).toEqual([{ startSeconds: 240, endSeconds: 300 }]);
  });
});

describe('interviewLinkSearch', () => {
  it('writes the start, the end and the parts', () => {
    expect(
      interviewLinkSearch(162.5, 351.25, [
        { startSeconds: 162.5, endSeconds: 240 },
        { startSeconds: 300, endSeconds: 351.25 },
      ])
    ).toEqual({ t: 162.5, te: 351.25, parts: '162.5-240,300-351.25' });
  });

  it('writes only the start without an end', () => {
    expect(interviewLinkSearch(162.5, null, [{ startSeconds: 162.5, endSeconds: 240 }])).toEqual({
      t: 162.5,
    });
  });

  it('omits the parts when there are none', () => {
    expect(interviewLinkSearch(162.5, 351.25, [])).toEqual({ t: 162.5, te: 351.25 });
  });
});

describe('interviewSpanOf — guest start', () => {
  it("reads the edge's guest start", () => {
    const span = interviewSpanOf(
      interview({
        primaryAssetEdge: { ...edge('00:02:42.5', '00:05:51.25'), guestStartTime: '00:03:10' },
      })
    );
    expect(span).toMatchObject({ kind: 'interview', guestStartSeconds: 190 });
  });

  it('falls back to the metadata guest start', () => {
    const span = interviewSpanOf(interview({ metadata: { interview: { guestStartTime: 200 } } }));
    expect(span?.guestStartSeconds).toBe(200);
  });

  it('drops a guest start at or before the start, or at or after the end', () => {
    for (const guestStartTime of ['00:02:42.5', '00:01:00', '00:05:51.25', '00:09:00']) {
      const span = interviewSpanOf(
        interview({ primaryAssetEdge: { ...edge('00:02:42.5', '00:05:51.25'), guestStartTime } })
      );
      expect(span?.guestStartSeconds).toBeNull();
    }
  });

  it('has no guest start by default', () => {
    expect(interviewSpanOf(interview())?.guestStartSeconds).toBeNull();
  });

  it("uses the edge's parts when the metadata has none", () => {
    const span = interviewSpanOf(
      interview({
        primaryAssetEdge: {
          ...edge(100, 400),
          parts: [
            { startTime: 100, endTime: 200 },
            { startTime: 300, endTime: 400 },
          ],
        },
      })
    );
    expect(span?.parts).toEqual([
      { startSeconds: 100, endSeconds: 200 },
      { startSeconds: 300, endSeconds: 400 },
    ]);
  });
});

describe('interviewSpanOf — monologue and story', () => {
  it('reads a monologue behind a contains-monologue edge, with no guest', () => {
    const span = interviewSpanOf({
      entityTypeId: 'monologue',
      metadata: { monologue: { guestStartTime: 50 } },
      primaryAssetId: 'hour-1',
      primaryAssetEdge: { ...edge(10, 100), relationshipType: 'contains-monologue' },
    });
    expect(span).toMatchObject({
      kind: 'monologue',
      startSeconds: 10,
      endSeconds: 100,
      parts: [{ startSeconds: 10, endSeconds: 100 }],
      breaks: [],
      guestStartSeconds: null,
    });
  });

  it('reads a monologue entity from its metadata', () => {
    const span = interviewSpanOf({
      entityTypeId: 'monologue',
      metadata: { monologue: { hourAssetId: 'hour-9', startTime: 60, endTime: 90 } },
      primaryAssetId: undefined,
      primaryAssetEdge: undefined,
    });
    expect(span).toMatchObject({ kind: 'monologue', assetId: 'hour-9', startSeconds: 60 });
  });

  it("reads a story's range and parts from its contains-story edge", () => {
    const span = interviewSpanOf({
      entityTypeId: 'story',
      metadata: {},
      primaryAssetId: 'hour-1',
      primaryAssetEdge: {
        ...edge(100, 900),
        relationshipType: 'contains-story',
        parts: [
          { startTime: 400, endTime: 900 },
          { startTime: 100, endTime: 300 },
        ],
      },
    });
    expect(span).toMatchObject({
      kind: 'story',
      assetId: 'hour-1',
      startSeconds: 100,
      endSeconds: 900,
      parts: [
        { startSeconds: 100, endSeconds: 300 },
        { startSeconds: 400, endSeconds: 900 },
      ],
      guestStartSeconds: null,
    });
  });

  it('has no story span without its edge (a story has no hour time of its own)', () => {
    expect(
      interviewSpanOf({
        entityTypeId: 'story',
        metadata: { story: { startTime: 10, endTime: 20, hourAssetId: 'hour-1' } },
        primaryAssetId: 'hour-1',
        primaryAssetEdge: undefined,
      })
    ).toBeNull();
  });
});

describe('spanLinkSearch', () => {
  const span = {
    startSeconds: 162.5,
    endSeconds: 351.25,
    parts: [{ startSeconds: 162.5, endSeconds: 351.25 }],
    guestStartSeconds: 190,
  };

  it('opens at the guest with the range from the start, and marks the guest', () => {
    expect(spanLinkSearch(span, 'guest')).toEqual({
      t: 190,
      ts: 162.5,
      te: 351.25,
      parts: '162.5-351.25',
      gj: 190,
    });
  });

  it('opens at the start and still marks the guest', () => {
    expect(spanLinkSearch(span, 'start')).toEqual({
      t: 162.5,
      te: 351.25,
      parts: '162.5-351.25',
      gj: 190,
    });
  });

  it('is the interview link without a guest, either way', () => {
    const plain = { ...span, guestStartSeconds: null };
    const expected = interviewLinkSearch(162.5, 351.25, plain.parts);
    expect(spanLinkSearch(plain, 'guest')).toEqual(expected);
    expect(spanLinkSearch(plain, 'start')).toEqual(expected);
  });
});
