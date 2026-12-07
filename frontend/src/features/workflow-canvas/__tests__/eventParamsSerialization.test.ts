/**
 * A trigger's event params survive save → reload.
 *
 * They are a node-level field beside `configuration`, so the
 * serializer carries them explicitly — a Save that dropped them would silently
 * empty every run's params. Names are data and must come back exactly as written.
 */

import { describe, expect, it } from 'vitest';
import {
  deserializePipeline,
  serializePipeline,
  type StoreNode,
} from '../services/pipelineSerializer';

const trigger = (eventParams?: Record<string, string> | null): StoreNode => ({
  id: 'n_trigger',
  type: 'aiNode',
  position: { x: 0, y: 0 },
  data: {
    type: 'service-event-trigger',
    label: 'Window ready',
    nodeType: 'service-event-trigger',
    alias: 'window_ready',
    category: 'trigger',
    executionPattern: 'eventbridge',
    fieldValues: {},
    ...(eventParams !== undefined ? { eventParams } : {}),
  },
});

describe('trigger event params through the pipeline serializer', () => {
  it('serializes onto the API node and reloads verbatim', () => {
    const eventParams = { window_id: 'window_id', range_start: 'range.start' };
    const payload = serializePipeline([trigger(eventParams)], []);
    expect(payload.configuration.nodes[0].eventParams).toEqual(eventParams);
    expect(payload.configuration.nodes[0].configuration).not.toHaveProperty('eventParams');

    const { nodes } = deserializePipeline(payload.configuration);
    expect(nodes[0].data.eventParams).toEqual(eventParams);
  });

  it('omits the key when none are declared, so other payloads are unchanged', () => {
    for (const none of [undefined, null, {}]) {
      const apiNode = serializePipeline([trigger(none)], []).configuration.nodes[0];
      expect('eventParams' in apiNode).toBe(false);
    }
  });
});
