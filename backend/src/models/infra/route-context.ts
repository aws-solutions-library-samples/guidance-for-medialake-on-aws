/**
 * The location-policy and input-location context of one runtime-model call.
 *
 * The tenant's `allowedLocations` / `allowedJurisdictions` come from its model policy; the
 * locations' status and jurisdictions from the runtime table. Every input the workers send
 * today is in a home bucket (an input outside home is refused before routing), so the input
 * location is `home`; the transfer broker will name a location's `modelctl-io` instead.
 *
 * A policy that cannot be read is an error, not "no policy": routing must never widen what a
 * tenant allowed because a read failed.
 */

import type { RoutePolicyContext } from '../application/route-chooser.js';
import type { ModelPolicy } from '../domain/models.js';
import { getModelPolicy } from './catalog-repository.js';
import { HOME_LOCATION_ID, type RuntimeDescriptorClient } from './runtime-descriptors.js';

export async function routeContextFor(
    tenantId: string,
    descriptors: RuntimeDescriptorClient | null,
    readPolicy: (tenantId: string) => Promise<ModelPolicy | null> = getModelPolicy,
): Promise<RoutePolicyContext | undefined> {
    if (!descriptors) return undefined;
    const [policy, locations] = await Promise.all([readPolicy(tenantId), descriptors.locations()]);
    return {
        allowedLocations: policy?.allowedLocations ?? [],
        allowedJurisdictions: policy?.allowedJurisdictions ?? [],
        inputLocationId: HOME_LOCATION_ID,
        locations,
    };
}
