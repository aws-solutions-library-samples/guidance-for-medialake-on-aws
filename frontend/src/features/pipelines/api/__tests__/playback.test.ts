/**
 * playback api — Unit Tests (page flattening).
 */

import { describe, it, expect } from 'vitest';
import { flattenPlaybackEvents, type PlaybackEvent } from '../playback';

function event(id: string): PlaybackEvent {
  return {
    schemaVersion: 1,
    eventId: id,
    eventType: 'step.completed',
    tenantId: 't',
    executionId: 'e',
    redriveEpoch: 0,
    eventProducer: 'sfn_events_ingest',
    factOrigin: 'sfn_history',
    source: 'sfn_history',
    '@timestamp': '2026-08-08T00:00:00+00:00',
    timestampSource: 'sfn_history',
  };
}

describe('flattenPlaybackEvents', () => {
  it('flattens pages preserving the pinned server order', () => {
    const data = {
      pages: [
        { items: [event('e1'), event('e2')], pagination: { nextCursor: 'c', hasMore: true } },
        { items: [event('e3')], pagination: { nextCursor: null, hasMore: false } },
      ],
    };
    expect(flattenPlaybackEvents(data).map((e) => e.eventId)).toEqual(['e1', 'e2', 'e3']);
  });

  it('tolerates undefined data and empty pages', () => {
    expect(flattenPlaybackEvents(undefined)).toEqual([]);
    expect(
      flattenPlaybackEvents({
        pages: [{ items: [], pagination: { nextCursor: null, hasMore: false } }],
      })
    ).toEqual([]);
  });
});
