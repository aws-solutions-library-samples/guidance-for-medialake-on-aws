/**
 * The Debug Console's invocation filter values, derived from what the connector's worker
 * does (its capabilities), never from its type.
 *
 * Each worker writes its own `invocation_outcome` / `invocation_origin` vocabulary, and the
 * invocations route filters by exact value, so a value no worker of this kind writes can
 * only ever answer "no invocations".
 */

import type { Capability } from '../types';

export interface InvocationVocabulary {
  outcomes: string[];
  origins: string[];
}

/** An object-store worker (`sync` / `notify`): one line per object it ingested. */
const INGEST: InvocationVocabulary = {
  outcomes: ['ingested', 'skipped', 'failed'],
  origins: ['realtime', 'sync'],
};

/** A live-source worker (`sources`): one line per source action, from the tick or the API. */
const SOURCES: InvocationVocabulary = {
  outcomes: ['observed', 'served', 'released', 'skipped', 'failed'],
  origins: ['tick', 'api'],
};

/** A worker that copies derived assets to the remote system: one line per copy step. */
const DERIVED_ASSET_SOURCES: InvocationVocabulary = {
  outcomes: [
    'cut_creating',
    'cut_appending',
    'cut_complete',
    'cut_attached',
    'cut_deleting',
    'cut_deleted',
    'cut_delete_failed',
    'failed',
  ],
  origins: ['tick', 'api'],
};

/**
 * A live-source worker that publishes its events: registering a watched
 * source, the tick's reconcile of each source and an operator's republish, beside the read
 * and release actions.
 */
const PUBLISHED_SOURCES: InvocationVocabulary = {
  outcomes: ['registered', 'reconciled', 'republished', 'served', 'released', 'skipped', 'failed'],
  origins: ['tick', 'api'],
};

const BY_CAPABILITY: Array<[Capability[], InvocationVocabulary]> = [
  [['sync', 'notify'], INGEST],
  [['sources'], SOURCES],
  [['create_derived_asset_sources'], DERIVED_ASSET_SOURCES],
  [['publish_events'], PUBLISHED_SOURCES],
];

/**
 * The outcomes and origins the connector's worker can report, de-duplicated in a stable
 * order. A connector whose capabilities name none of them (an older record) keeps the
 * object-store vocabulary the console always offered.
 */
export function invocationVocabulary(
  capabilities: readonly Capability[] | undefined
): InvocationVocabulary {
  const has = new Set(capabilities ?? []);
  const matched = BY_CAPABILITY.filter(([caps]) => caps.some((c) => has.has(c))).map(
    ([, vocabulary]) => vocabulary
  );
  const parts = matched.length > 0 ? matched : [INGEST];
  return {
    outcomes: [...new Set(parts.flatMap((p) => p.outcomes))],
    origins: [...new Set(parts.flatMap((p) => p.origins))],
  };
}
