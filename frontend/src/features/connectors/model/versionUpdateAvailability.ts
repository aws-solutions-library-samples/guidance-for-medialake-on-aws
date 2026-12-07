/**
 * Connector version status → the shared UpdateAvailability shape.
 *
 * Connectors version their own build, a different fact from template lineage, so
 * they keep their own compute and their own rich upgrade/rollback UI. But "a
 * newer version is available, it may be breaking" is the same NUDGE every
 * resource shows, so the connector maps its status onto the shared shape and
 * renders the one shared chip — `remedy.kind = connector_upgrade`.
 *
 * Pure; no compute of its own beyond the mapping.
 */
import type { UpdateAvailability } from '@/shared/api/updateAvailability';

import type { VersionStatus } from '../types';

/** Strip the connector version's `type#` prefix for display, matching the card. */
function bare(version: string): string {
  const parts = version.split('#');
  return parts.length > 1 ? parts[1] : version;
}

/**
 * Map a connector's {@link VersionStatus} onto the shared answer.
 *
 * `canUpgrade` is the connector's own "there is a newer build" decision — the
 * exact analogue of `update_available`. When it is false the connector is
 * current, and the chip renders nothing.
 */
export function connectorVersionStatusToUpdateAvailability(
  status: VersionStatus | undefined
): UpdateAvailability {
  if (!status || !status.canUpgrade) {
    return { state: 'current', currentVersion: status ? bare(status.current.version) : undefined };
  }
  const latest = bare(status.available.version);
  return {
    state: 'update_available',
    currentVersion: bare(status.current.version),
    latestVersion: latest,
    hasBreakingChanges: status.breakingChange,
    remedy: { kind: 'connector_upgrade', suggestedVersion: latest },
  };
}
