/**
 * useFleetHealth — per-connector band + lifecycle, plus rollup counts for the list.
 *
 * Derived from the connectors list alone. It used to fold in `/connectors/dlq/status`,
 * a fleet-wide aggregate that opened every connector's dead-letter queue on each call
 * and reported a `green | yellow | red` word of its own invention — a queue over ten
 * messages was "red", one to ten "yellow", as though the eleventh stuck message were
 * categorically worse than the tenth. That endpoint is retired.
 *
 * Dead-letter pressure has not stopped being visible; it moved to where it can be
 * acted on. Every connector's Tier-1 queue escalates into the platform failed-message
 * inbox, which groups failures and can replay them, and a single connector's counts
 * are on its own page. What this hook reports is the one thing the list genuinely
 * knows without a fan-out: the state each connector last recorded.
 */

import { useMemo } from 'react';
import {
  BAND_RANK,
  LIFECYCLE_INCLUDE_IN_ROLLUP,
  healthApplies,
  resolveLifecycle,
  type HealthBand,
  type Lifecycle,
} from '@/shared/types/health';
import { AWAITING_SETUP_STATUS } from '../model/setup';
import type { Connector } from '../types';

export interface ConnectorFleetStatus {
  /** Canonical band. `unknown` when the lifecycle says health does not apply. */
  band: HealthBand;
  lifecycle: Lifecycle;
  /** Whether the band is worth rendering, or a neutral lifecycle chip instead. */
  showsBand: boolean;
}

export type FleetHealthCounts = Record<HealthBand, number>;

export interface FleetHealth {
  statusById: Record<string, ConnectorFleetStatus>;
  counts: FleetHealthCounts;
  /** Connectors needing attention — `degraded` + `error`, matching BAND_SEVERITY. */
  attention: number;
}

const EMPTY_COUNTS = (): FleetHealthCounts => ({
  healthy: 0,
  unknown: 0,
  degraded: 0,
  error: 0,
});

/**
 * Project a connector's recorded status onto a band and a lifecycle.
 *
 * `error` is the only status that is a health claim; every other value describes
 * where the connector is in its lifecycle. A paused or provisioning connector gets
 * `unknown` rather than `healthy`, because an empty queue by design is not evidence
 * that anything works — the previous implementation returned `healthy` for an active
 * connector whose DLQ signal had simply not loaded yet.
 */
export function deriveConnectorFleetStatus(status: string): ConnectorFleetStatus {
  // A connector that waits for its customer-side setup is not configured yet: it is out
  // of the rollup and shows a neutral chip, like a paused one. (The shared lifecycle
  // aliases are fixed by the health contract, so the status is mapped here.)
  const lifecycle: Lifecycle =
    status === AWAITING_SETUP_STATUS ? 'not_configured' : resolveLifecycle(status);
  if (status === 'error') {
    return { band: 'error', lifecycle, showsBand: true };
  }
  const applies = healthApplies(lifecycle);
  return { band: applies ? 'healthy' : 'unknown', lifecycle, showsBand: applies };
}

/** Sort key: worst first, then connectors whose band does not apply. */
export function fleetSortRank(fleet: ConnectorFleetStatus): number {
  // Negated canonical rank so the highest rank (error) sorts first, and anything
  // excluded from the rollup sorts last. Reusing BAND_RANK rather than a second
  // ordering is the point: a local rank table is how the two got out of step before.
  if (!LIFECYCLE_INCLUDE_IN_ROLLUP[fleet.lifecycle]) return 1;
  return -BAND_RANK[fleet.band];
}

export function useFleetHealth(connectors: Connector[]): FleetHealth {
  return useMemo(() => {
    const statusById: Record<string, ConnectorFleetStatus> = {};
    const counts = EMPTY_COUNTS();

    for (const connector of connectors) {
      const fleet = deriveConnectorFleetStatus(connector.status);
      statusById[connector.connectorId] = fleet;
      counts[fleet.band] += 1;
    }

    return { statusById, counts, attention: counts.degraded + counts.error };
  }, [connectors]);
}
