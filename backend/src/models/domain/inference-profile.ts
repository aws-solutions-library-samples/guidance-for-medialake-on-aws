/**
 * Which id a Bedrock model is invoked with, and what that choice says about where
 * the request may be processed.
 *
 * Some Bedrock models cannot be invoked by their foundation-model id at all: they
 * are `INFERENCE_PROFILE`-only and must be called through a system-defined
 * cross-Region inference profile. There are two kinds of profile, and they are not
 * interchangeable:
 *
 *   - a GEOGRAPHIC profile (`us.`, `eu.`, `apac.`, `jp.`, `au.`, `ca.`, `in.`, `us-gov.`)
 *     routes the request among the Regions of one geography;
 *   - the GLOBAL profile (`global.`) may process the request in any commercial
 *     Region.
 *
 * The prefix cannot be derived from the deployment Region. TwelveLabs Pegasus 1.5
 * offers `us.` from the US Regions but only `global.` from eu-west-1 — there is no
 * `eu.` profile — so the historical rule (`eu-west-1` → `eu.`) produced an id that
 * does not exist. The catalog sync therefore DISCOVERS the profiles a Region offers
 * (`ListInferenceProfiles`) and records them on the model's row; this module picks
 * one. When no discovered profile applies to the call — the listing failed, it
 * found none for the model, or the call is made from another Region than the one
 * discovered — the geographic prefix is derived from the Region instead.
 *
 * Pure: no AWS SDK, so the policy gate (domain) and the Bedrock adapters (infra)
 * make the same decision from the same facts.
 */

/** Every system-defined inference-profile prefix, for "is this already a profile id?". */
export const INFERENCE_PROFILE_PREFIXES: readonly string[] = [
    'us-gov.',
    'us.',
    'eu.',
    'apac.',
    'jp.',
    'au.',
    'ca.',
    'in.',
    'global.',
];

/** The prefix of the global cross-Region inference profile. */
export const GLOBAL_PROFILE_PREFIX = 'global.';

/** The routing facts a decision needs; both `ProviderModel` and `ResolvedModel` carry them. */
export interface InferenceRoutingFacts {
    providerModelId: string;
    /** The Region the model is invoked from. */
    region: string;
    inferenceTypesSupported?: readonly string[];
    /** Discovered geographic profile id for {@link inferenceProfileRegion}, if any. */
    geoInferenceProfileId?: string;
    /** Discovered global profile id for {@link inferenceProfileRegion}, if any. */
    globalInferenceProfileId?: string;
    /**
     * The Region the profile ids were discovered in. Present exactly when discovery
     * ran for the row. A pointer that overrides the Region invalidates them, because
     * the set of profiles is a property of the Region the call is made from.
     */
    inferenceProfileRegion?: string;
}

/**
 * How a call reaches the model.
 *
 * - `model`: the foundation-model id itself (on-demand, in Region).
 * - `profile-id`: the caller named a profile id directly.
 * - `geo`: a discovered geographic profile.
 * - `global`: the global profile (discovered, or named by the caller).
 * - `derived`: a geographic prefix guessed from the Region — no discovered
 *   profile applies to this call (the listing failed or found nothing for this
 *   model, or the profiles were discovered for another Region).
 */
export type InferenceRoute = 'model' | 'profile-id' | 'geo' | 'global' | 'derived';

export interface InferenceTarget {
    /** The `modelId` to send to Bedrock. */
    id: string;
    route: InferenceRoute;
}

/** True when the id is already an inference-profile id or an ARN. */
export function isInferenceProfileId(id: string): boolean {
    const trimmed = id.trim();
    return trimmed.startsWith('arn:') || INFERENCE_PROFILE_PREFIXES.some((p) => trimmed.startsWith(p));
}

/**
 * The foundation-model id behind a profile id; anything else is returned trimmed.
 *
 * An ARN is returned untouched: an inference-profile ARN does not carry a bare model
 * id that could be recovered by trimming a prefix.
 */
export function stripInferenceProfilePrefix(id: string): string {
    const trimmed = id.trim();
    if (trimmed.startsWith('arn:')) return trimmed;
    const prefix = INFERENCE_PROFILE_PREFIXES.find((p) => trimmed.startsWith(p));
    return prefix ? trimmed.slice(prefix.length) : trimmed;
}

/** True when the model must be invoked through a profile (it supports no on-demand call). */
export function requiresInferenceProfile(facts: Pick<InferenceRoutingFacts, 'inferenceTypesSupported'>): boolean {
    const types = (facts.inferenceTypesSupported ?? []).map((t) => t.toUpperCase());
    return types.includes('INFERENCE_PROFILE') && !types.includes('ON_DEMAND');
}

/**
 * The geographic prefixes acceptable for a Region, most local first.
 *
 * Only these are used. A geography the Region does not belong to is never chosen
 * silently: sending a São Paulo request to a `us.` profile would move it to another
 * geography exactly as `global.` does, without anyone having chosen that.
 * Canada keeps its historical `us.` fallback (the rule this replaces mapped every
 * `ca-` Region to `us`), behind the in-country `ca.` profile.
 */
export function geoProfilePreference(region: string): readonly string[] {
    const r = region.toLowerCase();
    if (r.startsWith('us-gov-')) return ['us-gov'];
    if (r.startsWith('us-')) return ['us'];
    if (r.startsWith('ca-')) return ['ca', 'us'];
    if (r.startsWith('eu-')) return ['eu'];
    if (r === 'ap-northeast-1' || r === 'ap-northeast-3') return ['jp', 'apac'];
    if (r === 'ap-southeast-2' || r === 'ap-southeast-4') return ['au', 'apac'];
    // India: Sonnet 5 offers an `in.` profile from Mumbai and Hyderabad and no `apac.`.
    if (r === 'ap-south-1' || r === 'ap-south-2') return ['in', 'apac'];
    if (r.startsWith('ap-')) return ['apac'];
    return [];
}

/**
 * The geographic prefix derived from a Region, or null.
 *
 * Used when no discovered profile applies to the call (see `selectInferenceTarget`).
 */
export function derivedGeoPrefix(region: string): string | null {
    const r = region.toLowerCase();
    if (r.startsWith('us-gov-')) return 'us-gov';
    if (r.startsWith('us-')) return 'us';
    if (r.startsWith('eu-')) return 'eu';
    if (r.startsWith('ap-')) return 'apac';
    if (r.startsWith('ca-')) return 'us';
    return null;
}

/**
 * The geography a Region belongs to for pin decisions.
 *
 * `derivedGeoPrefix` maps Canada to `us` because that is the profile a Canadian call
 * falls back to. For a pin Canada is its own geography, as it is for the infra
 * resolver (`BedrockModels.geo_preference` prefers `ca.`): a us-east-1 pin would
 * otherwise move a Canadian deployment's data to the US.
 */
function pinGeography(region: string): string | null {
    return region.toLowerCase().startsWith('ca-') ? 'ca' : derivedGeoPrefix(region);
}

/**
 * Whether a Region pinned on a model pointer may override the catalog row's Region.
 *
 * A pin within the deployment's geography is honoured (us-east-1 → us-west-2). A pin
 * that leaves it is not: shipped templates pin us-east-1, and an EU or Canadian
 * deployment must not process data in the US because a template was authored there.
 * Two Regions with no derivable geography are the same only when they are the same
 * Region.
 */
export function pinnedRegionApplies(
    pointerRegion: string | undefined,
    catalogRegion: string | undefined,
): boolean {
    if (!pointerRegion || !catalogRegion) return true;
    const pinned = pinGeography(pointerRegion);
    const catalog = pinGeography(catalogRegion);
    if (pinned === null && catalog === null) {
        return pointerRegion.toLowerCase() === catalogRegion.toLowerCase();
    }
    return pinned === catalog;
}

/** Whether the discovered profile ids on a row apply to the Region of this call. */
function discoveredForRegion(facts: InferenceRoutingFacts): boolean {
    return (
        facts.inferenceProfileRegion !== undefined &&
        facts.inferenceProfileRegion.toLowerCase() === facts.region.toLowerCase()
    );
}

/**
 * Pick the id to invoke a Bedrock model with.
 *
 * Geographic before global, always: a geographic profile keeps the request in the
 * deployment's geography, the global one does not. Whether a `global` route is
 * PERMITTED is the tenant policy's decision (`policyRefusal`), taken before any
 * call; this function only reports which route the model needs.
 */
export function selectInferenceTarget(facts: InferenceRoutingFacts): InferenceTarget {
    const id = facts.providerModelId.trim();

    if (id.startsWith(GLOBAL_PROFILE_PREFIX)) return { id, route: 'global' };
    if (isInferenceProfileId(id)) return { id, route: 'profile-id' };
    if (!requiresInferenceProfile(facts)) return { id, route: 'model' };

    if (discoveredForRegion(facts)) {
        if (facts.geoInferenceProfileId) return { id: facts.geoInferenceProfileId, route: 'geo' };
        if (facts.globalInferenceProfileId) {
            return { id: facts.globalInferenceProfileId, route: 'global' };
        }
    }

    const prefix = derivedGeoPrefix(facts.region);
    return prefix ? { id: `${prefix}.${id}`, route: 'derived' } : { id, route: 'model' };
}

/** True when invoking this model would use the global cross-Region profile. */
export function routesGlobally(facts: InferenceRoutingFacts): boolean {
    return selectInferenceTarget(facts).route === 'global';
}

/**
 * Classify one system-defined profile id for a Region's catalog row.
 *
 * Returns the bare model id it routes to and whether it is the global profile or a
 * geographic one acceptable for `region`; `null` for a profile this Region should
 * not use (another geography's, or an id with an unknown prefix).
 */
export function classifyProfileForRegion(
    profileId: string,
    region: string,
): { modelId: string; scope: 'geo' | 'global'; prefix: string } | null {
    const trimmed = profileId.trim();
    const dot = trimmed.indexOf('.');
    if (dot <= 0) return null;
    const prefix = trimmed.slice(0, dot);
    const modelId = trimmed.slice(dot + 1);
    if (!modelId) return null;
    if (`${prefix}.` === GLOBAL_PROFILE_PREFIX) return { modelId, scope: 'global', prefix };
    return geoProfilePreference(region).includes(prefix) ? { modelId, scope: 'geo', prefix } : null;
}
