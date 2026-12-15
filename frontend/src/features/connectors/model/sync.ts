/**
 * How a connector's sync runs, read from what its version declares (never its type).
 *
 * `sync` is the capability that answers "Sync". A type that also polls runs its own
 * sync in its worker (the `worker` engine): it walks the remote system itself and
 * reports progress, so it can sync one watched source too, and none of the S3 Batch
 * views (batch card, pipeline, logs) exist for its jobs. A type that does not poll
 * syncs through S3 Batch and the shared sync queue (the `batch` engine).
 * Mirrors `sync_engine` in the Connectors service.
 */
import type { Capability, Connector } from '../types';

export type SyncEngine = 'batch' | 'worker';

export function syncEngine(
  connector: Pick<Connector, 'capabilities'> | null | undefined
): SyncEngine | null {
  const capabilities: readonly Capability[] = connector?.capabilities ?? [];
  if (!capabilities.includes('sync')) return null;
  return capabilities.includes('poll') ? 'worker' : 'batch';
}

/** Whether one watched source can be synced on its own (a worker-engine type that watches sources). */
export function canSyncSources(connector: Pick<Connector, 'capabilities'> | null | undefined) {
  return syncEngine(connector) === 'worker' && !!connector?.capabilities?.includes('sources');
}
