/**
 * The template package whose pipelines process what a connector type publishes.
 *
 * A connector whose version declares `publish_events` only receives, translates and
 * publishes; the pipelines that act on its events ship in an opt-in package from the
 * templates catalog. The UI says when that package,
 * or one of its pipelines, is missing. Keyed by connector type, as the connectors
 * service keys the detail types a type's worker may publish
 * (`backend/src/connectors/domain/published_events.py`); a type that is not listed shows
 * no notice.
 *
 * Pipeline names are the catalog resources' own names (proper nouns, not copy).
 */

import type { Capability } from '../types';

export interface EventPackagePipeline {
  /** The catalog resource ref (`resource_ref` in the package manifest). */
  resourceRef: string;
  /** The pipeline's catalog name. */
  name: string;
}

export interface EventPackage {
  /** The package's catalog id (`package_id`). */
  packageId: string;
  /** The pipelines the package installs, each of which the connector's events need. */
  pipelines: readonly EventPackagePipeline[];
}

const EVENT_PACKAGES: Readonly<Record<string, EventPackage>> = {
  tams: {
    packageId: 'tams-default-pipelines',
    pipelines: [
      { resourceRef: 'default-tams-pipeline', name: 'Default TAMS Pipeline' },
      { resourceRef: 'tams-webhook-pipeline', name: 'TAMS Webhook Pipeline' },
    ],
  },
};

/**
 * The package a connector's events need, or null when it publishes none (its version does
 * not declare `publish_events`) or no package is known for its type.
 */
export function eventPackageFor(
  connectorType: string | null | undefined,
  capabilities: readonly Capability[] | null | undefined
): EventPackage | null {
  if (!connectorType || !(capabilities ?? []).includes('publish_events')) return null;
  return EVENT_PACKAGES[connectorType.trim().toLowerCase()] ?? null;
}
