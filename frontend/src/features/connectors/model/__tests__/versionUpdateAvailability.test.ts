/**
 * connectorVersionStatusToUpdateAvailability — the connector → shared-shape map.
 *
 * Pins that a connector's own `canUpgrade`/`breakingChange` maps onto the shared
 * update-availability answer with the connector_upgrade remedy, and that the
 * `type#version` prefix is stripped.
 */
import { describe, expect, it } from 'vitest';

import type { VersionStatus } from '../../types';
import { connectorVersionStatusToUpdateAvailability } from '../versionUpdateAvailability';

function status(over: Partial<VersionStatus> = {}): VersionStatus {
  return {
    current: { version: 's3#1.0.0', deployedAt: '2026-01-01T00:00:00Z' },
    available: { version: 's3#1.4.0', releaseDate: '2026-02-01T00:00:00Z' },
    canUpgrade: true,
    breakingChange: false,
    ...over,
  } as VersionStatus;
}

describe('connectorVersionStatusToUpdateAvailability', () => {
  it('maps an upgradeable connector to update_available with a connector_upgrade remedy', () => {
    const ua = connectorVersionStatusToUpdateAvailability(status());
    expect(ua.state).toBe('update_available');
    expect(ua.currentVersion).toBe('1.0.0');
    expect(ua.latestVersion).toBe('1.4.0');
    expect(ua.remedy?.kind).toBe('connector_upgrade');
    expect(ua.remedy?.suggestedVersion).toBe('1.4.0');
  });

  it('carries the breaking flag through', () => {
    const ua = connectorVersionStatusToUpdateAvailability(status({ breakingChange: true }));
    expect(ua.hasBreakingChanges).toBe(true);
  });

  it('is current when the connector cannot upgrade', () => {
    const ua = connectorVersionStatusToUpdateAvailability(status({ canUpgrade: false }));
    expect(ua.state).toBe('current');
    expect(ua.currentVersion).toBe('1.0.0');
    expect(ua.latestVersion).toBeUndefined();
  });

  it('is current for an undefined status', () => {
    const ua = connectorVersionStatusToUpdateAvailability(undefined);
    expect(ua.state).toBe('current');
  });
});
