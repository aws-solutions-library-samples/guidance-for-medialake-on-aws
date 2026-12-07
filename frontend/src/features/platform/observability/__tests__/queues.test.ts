import { describe, expect, it } from 'vitest';
import { commonNamePrefix, pairQueues, parsePipelineQueue } from '../utils/queues';

const q = (name: string, role = 'main', replayTarget = '') => ({ name, role, replayTarget });

describe('pairQueues', () => {
  it('pairs a redrive DLQ with the queue named by its replay target', () => {
    const pairs = pairQueues([q('a'), q('a-dlq', 'dlq', 'a')]);
    expect(pairs).toHaveLength(1);
    expect(pairs[0].main?.name).toBe('a');
    expect(pairs[0].dlq?.name).toBe('a-dlq');
  });

  it('keeps a DLQ with no source queue as its own row', () => {
    const pairs = pairQueues([q('a'), q('worker-dlq', 'dlq')]);
    expect(pairs.map((p) => [p.main?.name, p.dlq?.name])).toEqual([
      ['a', undefined],
      [undefined, 'worker-dlq'],
    ]);
  });

  it('never drops a second DLQ claiming the same queue', () => {
    const pairs = pairQueues([q('a'), q('a-dlq', 'dlq', 'a'), q('a-dlq2', 'dlq', 'a')]);
    expect(pairs).toHaveLength(2);
    expect(pairs[1].dlq?.name).toBe('a-dlq2');
  });

  it('keeps a DLQ whose replay target is not in the list', () => {
    expect(pairQueues([q('x-dlq', 'dlq', 'gone')])).toEqual([
      { name: 'x-dlq', dlq: q('x-dlq', 'dlq', 'gone'), failureSearch: 'x-dlq' },
    ]);
  });
});

describe('commonNamePrefix', () => {
  it('cuts at the last shared separator', () => {
    expect(commonNamePrefix(['x2-dev-assets-index', 'x2-dev-audit-ingest'])).toBe('x2-dev-');
  });

  it('trims only the deployment prefix, never into the queue’s own name', () => {
    expect(
      commonNamePrefix(['x2-dev-pipe-Video-x1-trigger', 'x2-dev-pipe-Video-x1-trigger-dlq'])
    ).toBe('x2-dev-');
    expect(commonNamePrefix(['x2-dev-assets-index'])).toBe('x2-dev-');
  });

  it('is empty when names share no whole deployment prefix', () => {
    expect(commonNamePrefix(['x2-dev-a', 'ex2-dev-b'])).toBe('');
    expect(commonNamePrefix(['m2-a', 'm2-b'])).toBe('');
    expect(commonNamePrefix([])).toBe('');
  });
});

describe('parsePipelineQueue', () => {
  it('splits a runtime pipeline queue name into stem, pipeline and part', () => {
    expect(
      parsePipelineQueue('x2-dev-pipe-Default-Image-Pipeline-aec883affd6b-trigger-dlq')
    ).toEqual({
      stem: 'x2-dev-pipe-Default-Image-Pipeline-aec883affd6b',
      pipeline: 'Default-Image-Pipeline',
      part: 'trigger-dlq',
    });
  });

  it('ignores queues that are not runtime pipeline queues', () => {
    expect(parsePipelineQueue('x2-dev-pipeline-indexer-dlq')).toBeUndefined();
    expect(parsePipelineQueue('x2-dev-assets-index')).toBeUndefined();
  });
});
