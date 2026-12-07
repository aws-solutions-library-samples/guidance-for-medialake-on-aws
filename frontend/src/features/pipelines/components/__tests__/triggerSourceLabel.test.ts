/**
 * Trigger-source display formatting.
 *
 * The executions table used to print the raw machine key
 * (`media-lake.connectors/ObjectIngested`). These rows pin the two properties
 * that matter: the label reads as words, and the raw value is never lost — it
 * stays available as the tooltip, because it is what the `trigger_source` filter
 * matches on.
 */

import { describe, expect, it } from 'vitest';
import { formatTriggerSource } from '../triggerSourceLabel';

describe('formatTriggerSource', () => {
  it('drops the media-lake namespace and humanizes the event', () => {
    expect(formatTriggerSource('media-lake.connectors/ObjectIngested')).toEqual({
      label: 'Connectors — Object ingested',
      title: 'media-lake.connectors/ObjectIngested',
    });
    expect(formatTriggerSource('media-lake.assets/AssetCreated').label).toBe(
      'Assets — Asset created'
    );
    expect(formatTriggerSource('media-lake.pipelines/PipelineTriggerRequested').label).toBe(
      'Pipelines — Pipeline trigger requested'
    );
  });

  it('keeps the raw value as the tooltip', () => {
    const raw = 'media-lake.connectors/ObjectIngested';
    expect(formatTriggerSource(raw).title).toBe(raw);
  });

  it('handles a non-Media-Lake source without mangling it', () => {
    // AWS-native sources reach the trigger worker too (e.g. a schedule).
    expect(formatTriggerSource('aws.scheduler/ScheduledEvent').label).toBe(
      'Aws scheduler — Scheduled event'
    );
  });

  it('preserves acronym runs while sentence-casing the rest', () => {
    expect(formatTriggerSource('media-lake.auth/APIKeyRotated').label).toBe(
      'Auth — API key rotated'
    );
  });

  it('passes an unrecognised shape through rather than guessing', () => {
    // No separator: humanized, but no domain is invented.
    expect(formatTriggerSource('manual').label).toBe('manual');
    expect(formatTriggerSource('SomethingHappened').label).toBe('Something happened');
    // A trailing separator is not a domain/event pair — passed through verbatim
    // rather than reformatted into something that misrepresents it.
    expect(formatTriggerSource('media-lake.assets/').label).toBe('media-lake.assets/');
  });

  it('returns nothing to render for an absent value', () => {
    expect(formatTriggerSource(undefined)).toEqual({ label: '', title: '' });
    expect(formatTriggerSource(null)).toEqual({ label: '', title: '' });
    expect(formatTriggerSource('   ')).toEqual({ label: '', title: '' });
  });
});
