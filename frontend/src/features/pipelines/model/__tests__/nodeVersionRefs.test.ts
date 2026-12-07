/**
 * pipelineNodeVersionPairs — the one source of a pipeline's pinned node versions.
 *
 * The defect this pins: the pipelines list payload omits `configuration`, so
 * deriving node refs from `configuration.nodes` yielded an always-empty set and
 * the node-update count chip could never render. The list must read the indexed
 * `nodeVersions` projection.
 */
import { describe, expect, it } from 'vitest';

import { pipelineNodeVersionPairs } from '../nodeVersionRefs';
import type { Pipeline } from '../../types';

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    pipelineId: 'p-1',
    name: 'P',
    description: '',
    status: 'deployed',
    active: true,
    currentVersion: 1,
    ...over,
  } as Pipeline;
}

describe('pipelineNodeVersionPairs', () => {
  it('reads the indexed nodeVersions projection when configuration is absent (the list case)', () => {
    const pairs = pipelineNodeVersionPairs(
      pipeline({ nodeVersions: ['transcribe@1.0.0', 'summarize@2.1.0'] })
    );
    expect(pairs).toEqual([
      { nodeId: 'transcribe', version: '1.0.0', key: 'transcribe@1.0.0' },
      { nodeId: 'summarize', version: '2.1.0', key: 'summarize@2.1.0' },
    ]);
  });

  it('prefers configuration.nodes when present (the live graph)', () => {
    const pairs = pipelineNodeVersionPairs(
      pipeline({
        nodeVersions: ['stale@0.0.1'],
        configuration: {
          edges: [],
          nodes: [
            {
              nodeType: 'transcribe',
              instanceId: 'n1',
              alias: 'T',
              category: 'ai',
              executionPattern: 'lambda',
              version: '1.4.0',
            },
          ],
        },
      } as Partial<Pipeline>)
    );
    expect(pairs).toEqual([{ nodeId: 'transcribe', version: '1.4.0', key: 'transcribe@1.4.0' }]);
  });

  it('de-duplicates repeated pairs', () => {
    expect(
      pipelineNodeVersionPairs(pipeline({ nodeVersions: ['a@1.0.0', 'a@1.0.0'] }))
    ).toHaveLength(1);
  });

  it('splits on the LAST @ so a node id containing @ still parses', () => {
    expect(pipelineNodeVersionPairs(pipeline({ nodeVersions: ['ns@team/node@2.0.0'] }))).toEqual([
      { nodeId: 'ns@team/node', version: '2.0.0', key: 'ns@team/node@2.0.0' },
    ]);
  });

  it('skips malformed entries rather than guessing a version', () => {
    expect(
      pipelineNodeVersionPairs(
        pipeline({
          nodeVersions: ['noversion', '@1.0.0', 'trailing@', '', 42 as unknown as string],
        })
      )
    ).toEqual([]);
  });

  it('returns empty when neither shape is present (older document)', () => {
    expect(pipelineNodeVersionPairs(pipeline())).toEqual([]);
  });
});
