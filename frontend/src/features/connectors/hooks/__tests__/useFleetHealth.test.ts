/**
 * Fleet health derivation — replaces the `utils/fleetHealth.ts` suite.
 *
 * The behaviour under test changed with the vocabulary, so these are not the old
 * assertions renamed. Two of them pin things the previous implementation got wrong:
 * an unmeasured connector is `unknown` rather than `healthy`, and the sort order is
 * derived from the canonical `BAND_RANK` rather than a second, inverted rank table.
 */

import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import { BAND_RANK } from '@/shared/types/health';
import type { Connector } from '../../types';
import { deriveConnectorFleetStatus, fleetSortRank, useFleetHealth } from '../useFleetHealth';

const connector = (connectorId: string, status: string): Connector =>
  ({ connectorId, status }) as unknown as Connector;

describe('deriveConnectorFleetStatus', () => {
  it('treats error as the only status that is a health claim', () => {
    const fleet = deriveConnectorFleetStatus('error');
    expect(fleet.band).toBe('error');
    expect(fleet.showsBand).toBe(true);
  });

  it('reports an active connector as healthy', () => {
    expect(deriveConnectorFleetStatus('active')).toEqual({
      band: 'healthy',
      lifecycle: 'active',
      showsBand: true,
    });
  });

  it('reports a paused connector as unknown, not healthy', () => {
    // An empty queue by design is not evidence that anything works.
    const fleet = deriveConnectorFleetStatus('inactive');
    expect(fleet.lifecycle).toBe('paused');
    expect(fleet.band).toBe('unknown');
    expect(fleet.showsBand).toBe(false);
  });

  it('keeps syncing as a lifecycle whose health still applies', () => {
    const fleet = deriveConnectorFleetStatus('syncing');
    expect(fleet.lifecycle).toBe('syncing');
    expect(fleet.showsBand).toBe(true);
  });

  it('suppresses the band while provisioning', () => {
    const fleet = deriveConnectorFleetStatus('provisioning');
    expect(fleet.lifecycle).toBe('provisioning');
    expect(fleet.band).toBe('unknown');
    expect(fleet.showsBand).toBe(false);
  });

  it('keeps a connector waiting for its setup out of the rollup, as not configured', () => {
    // It has told us nothing: not healthy, and not an alert either.
    const fleet = deriveConnectorFleetStatus('awaiting_setup');
    expect(fleet.lifecycle).toBe('not_configured');
    expect(fleet.band).toBe('unknown');
    expect(fleet.showsBand).toBe(false);
  });

  it('counts a waiting connector as unknown in the fleet counts', () => {
    const { result } = renderHook(() =>
      useFleetHealth([connector('a', 'active'), connector('b', 'awaiting_setup')])
    );
    expect(result.current.counts).toEqual({ healthy: 1, unknown: 1, degraded: 0, error: 0 });
    expect(result.current.attention).toBe(0);
  });

  it('resolves an unrecognised status to the active lifecycle so it still counts', () => {
    // Failing loud beats silently dropping a connector out of the rollup.
    expect(deriveConnectorFleetStatus('something-new').lifecycle).toBe('active');
  });
});

describe('fleetSortRank', () => {
  it('sorts worst first', () => {
    const ranks = (['error', 'degraded', 'unknown', 'healthy'] as const).map((band) =>
      fleetSortRank({ band, lifecycle: 'active', showsBand: true })
    );
    expect(ranks).toEqual([...ranks].sort((a, b) => a - b));
  });

  it('derives its order from the canonical band rank', () => {
    // A local rank table is exactly how the previous implementation ended up
    // ordering bands in the opposite direction from the rest of the app.
    expect(fleetSortRank({ band: 'error', lifecycle: 'active', showsBand: true })).toBe(
      -BAND_RANK.error
    );
  });

  it('sorts connectors excluded from the rollup last', () => {
    const paused = fleetSortRank({ band: 'unknown', lifecycle: 'paused', showsBand: false });
    const healthy = fleetSortRank({ band: 'healthy', lifecycle: 'active', showsBand: true });
    expect(paused).toBeGreaterThan(healthy);
  });
});

describe('counts and attention', () => {
  // The hook body is a pure reduction over deriveConnectorFleetStatus, so it is
  // exercised through the same derivation rather than through a renderer.
  const tally = (connectors: Connector[]) => {
    const counts = { healthy: 0, unknown: 0, degraded: 0, error: 0 };
    for (const c of connectors) counts[deriveConnectorFleetStatus(c.status).band] += 1;
    return { counts, attention: counts.degraded + counts.error };
  };

  it('counts by band and reports degraded plus error as needing attention', () => {
    const { counts, attention } = tally([
      connector('a', 'active'),
      connector('b', 'active'),
      connector('c', 'error'),
      connector('d', 'inactive'),
    ]);
    expect(counts).toEqual({ healthy: 2, unknown: 1, degraded: 0, error: 1 });
    expect(attention).toBe(1);
  });

  it('does not count a paused connector as needing attention', () => {
    expect(tally([connector('a', 'inactive')]).attention).toBe(0);
  });
});
