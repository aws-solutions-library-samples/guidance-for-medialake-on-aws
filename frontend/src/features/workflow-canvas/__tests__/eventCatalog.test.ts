/**
 * `SERVICE_EVENT_CATALOG` — the service-event-trigger's event list.
 *
 * The entities entry is pinned because the trigger's usefulness for the location
 * auto-resolve flow depends on `EntityCreated` being offerable at all: the node's
 * `service` enum and this catalog are two halves of one contract, and a source present
 * in one but absent from the other is a picker that offers a service with no events
 * (or events for a service you cannot select).
 */

import { describe, expect, it } from 'vitest';
import { SERVICE_EVENT_CATALOG } from '../config/eventCatalog';

describe('SERVICE_EVENT_CATALOG', () => {
  it('offers the entities service with the lifecycle events a pipeline can react to', () => {
    const entities = SERVICE_EVENT_CATALOG['media-lake.entities'];
    expect(entities).toBeDefined();
    const values = entities.map((e) => e.value);
    // EntityCreated is the one the location auto-resolve flow triggers on.
    expect(values).toContain('EntityCreated');
    expect(values).toContain('EntityUpdated');
    expect(values).toContain('EntityDeleted');
  });

  it('offers the eleven TAMS store events and the derived-source event', () => {
    const connectors = SERVICE_EVENT_CATALOG['media-lake.connectors'].map((e) => e.value);
    for (const name of [
      'TamsFlowSegmentsAdded',
      'TamsFlowSegmentsDeleted',
      'TamsFlowCreated',
      'TamsFlowUpdated',
      'TamsFlowDeleted',
      'TamsSourceCreated',
      'TamsSourceUpdated',
      'TamsSourceDeleted',
      'TamsSourceWatched',
      'TamsSourceIdle',
      'TamsRenditionsRefreshDue',
    ]) {
      expect(connectors).toContain(name);
    }
    const pipelines = SERVICE_EVENT_CATALOG['media-lake.pipelines'];
    expect(pipelines).toContainEqual({
      value: 'TamsDerivedSourceCreated',
      label: 'TAMS Derived Source Created',
    });
  });

  it('offers the reviews service with its four events', () => {
    const reviews = SERVICE_EVENT_CATALOG['media-lake.reviews'];
    expect(reviews.map((e) => e.value)).toEqual([
      'ReviewCreated',
      'ReviewSubjectDecided',
      'ReviewChangesRequested',
      'ReviewSlaBreached',
    ]);
  });

  it('gives every event a value and a human label', () => {
    for (const [source, events] of Object.entries(SERVICE_EVENT_CATALOG)) {
      expect(events.length, source).toBeGreaterThan(0);
      for (const e of events) {
        expect(e.value, `${source} value`).toMatch(/^[A-Za-z]+$/);
        expect(e.label.trim(), `${source} label`).not.toBe('');
      }
    }
  });
});
