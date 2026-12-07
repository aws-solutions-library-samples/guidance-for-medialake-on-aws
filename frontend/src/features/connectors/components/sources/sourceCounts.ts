/**
 * How a connector's watched sources stand, counted from `GET /connectors/{id}/sources`:
 * how many are watched, live, stalled, and failing (their last observation recorded an
 * error). The page's source cards and the list card's "Sources failing" read it.
 */

import type { ConnectorSource } from '../../types';

export interface SourceCounts {
  watched: number;
  live: number;
  stalled: number;
  failing: number;
}

export function sourceCounts(sources: readonly ConnectorSource[]): SourceCounts {
  return {
    watched: sources.length,
    live: sources.filter((source) => source.liveness === 'live').length,
    stalled: sources.filter((source) => source.liveness === 'stalled').length,
    failing: sources.filter((source) => Boolean(source.error)).length,
  };
}
