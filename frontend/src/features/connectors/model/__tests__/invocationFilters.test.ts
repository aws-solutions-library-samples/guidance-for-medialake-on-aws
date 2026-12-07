import { describe, expect, it } from 'vitest';
import { invocationVocabulary } from '../invocationFilters';

describe('invocationVocabulary', () => {
  it('offers an object-store worker its ingest outcomes and queue origins', () => {
    expect(invocationVocabulary(['browse', 'sync', 'upload'])).toEqual({
      outcomes: ['ingested', 'skipped', 'failed'],
      origins: ['realtime', 'sync'],
    });
  });

  it('offers a live-source worker its source actions and copy steps, without ingest values', () => {
    const vocabulary = invocationVocabulary([
      'poll',
      'sources',
      'read_range',
      'create_derived_asset_sources',
    ]);
    expect(vocabulary.outcomes).toEqual([
      'observed',
      'served',
      'released',
      'skipped',
      'failed',
      'cut_creating',
      'cut_appending',
      'cut_complete',
      'cut_attached',
      'cut_deleting',
      'cut_deleted',
      'cut_delete_failed',
    ]);
    expect(vocabulary.origins).toEqual(['tick', 'api']);
  });

  it('leaves the copy steps out for a live-source worker that does not create sources', () => {
    const vocabulary = invocationVocabulary(['poll', 'sources', 'read_range']);
    expect(vocabulary.outcomes).not.toContain('cut_creating');
    expect(vocabulary.outcomes).toContain('observed');
  });

  it('offers a worker that publishes its events its registration, reconcile and republish', () => {
    const vocabulary = invocationVocabulary([
      'poll',
      'sources',
      'read_range',
      'publish_events',
      'source_preview',
    ]);
    expect(vocabulary.outcomes).toEqual(
      expect.arrayContaining(['registered', 'reconciled', 'republished', 'served', 'released'])
    );
    expect(vocabulary.outcomes).not.toContain('cut_creating');
  });

  it('keeps the object-store vocabulary for a connector that reports no capability', () => {
    expect(invocationVocabulary(undefined)).toEqual(invocationVocabulary(['sync']));
    expect(invocationVocabulary([])).toEqual(invocationVocabulary(['sync']));
  });
});
