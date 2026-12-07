/**
 * Model policy enforcement — allowlist/blocklist with wildcard glob matching.
 *
 * Pure functions, NO AWS SDK imports.
 *
 * Pattern format: `{provider}/{modelId-pattern}` with `*` wildcard support.
 * Examples:
 *   - `bedrock/*` matches all Bedrock models
 *   - `bedrock/anthropic.claude-*` matches all Claude models on Bedrock
 *   - `fireworks/accounts/fireworks/models/llama-*` matches Llama models on Fireworks
 *
 */

import { routesGlobally } from './inference-profile.js';
import type { ModelPolicy, ResolvedModel, ResolvedSource } from './models.js';

/**
 * Error thrown when a model invocation violates the tenant's policy.
 *
 * Uses HTTP 403 with error code `MODEL_NOT_ALLOWED` so the middleware
 * can map it to the correct API response.
 */
export class ForbiddenError extends Error {
    public readonly code: string;
    public readonly statusCode: number;

    /**
     * @param code   Machine-readable refusal code; also the default message.
     * @param message Human-readable reason. Optional, and defaults to the code so
     *   every existing call site keeps the message it already produced. Worth
     *   passing whenever the caller cannot act on the code alone — a bare
     *   `MODEL_TRAINS_ON_INPUT` says what was refused but not that a tenant setting
     *   governs it, which is the only part the reader can do anything about.
     */
    constructor(code = 'MODEL_NOT_ALLOWED', message?: string) {
        super(message ?? code);
        this.code = code;
        this.statusCode = 403;
        this.name = 'ForbiddenError';
    }
}

/**
 * Glob matching with `*` wildcard for `{provider}/{modelId-pattern}` format.
 *
 * Each `*` matches zero or more of any character.
 *
 * @param value - The actual model string, e.g. `bedrock/anthropic.claude-3-5-sonnet`
 * @param pattern - The glob pattern, e.g. `bedrock/anthropic.claude-*`
 * @returns true if the value matches the glob pattern
 */
export function globMatch(value: string, pattern: string): boolean {
    // Convert glob pattern to regex:
    // 1. Escape all regex-special characters
    // 2. Replace escaped \* back with .* for wildcard semantics
    const escaped = pattern.replace(/[.+?^${}()|[\]\\]/g, String.raw`\$&`);
    const regexStr = `^${escaped.replace(/\*/g, '.*')}$`;
    return new RegExp(regexStr).test(value);
}

/**
 * Whether a policy permits models the provider may train on.
 *
 * No policy reads as DENY. That is the opposite of how a missing policy behaves for
 * reach (every model allowed), and the asymmetry is deliberate: the other fields
 * control which models a tenant may *reach*, and a wrong answer is an outage. This
 * one controls whether customer prompts and completions leave the account as
 * training data, and a wrong answer is unrecoverable — the data is already gone.
 *
 * The cost of that choice is real and bounded: a tenant wanting the cheaper tier
 * must set one flag. The cost of the other default is that the first tenant to sync
 * a training-eligible catalog starts sending data upstream without ever being asked.
 */
export function trainingEligibilityAllowed(policy: ModelPolicy | null): boolean {
    return policy?.allowTrainingEligibleModels === true;
}

/** The facts about a model that the policy decides on. */
export interface PolicySubject {
    providerId: string;
    providerModelId: string;
    trainsOnInput?: boolean;
    /**
     * How the model was selected. Absent is read as a DIRECT reference: the only
     * caller that omits it is the `/selectable` picker feed, which is asking
     * precisely "could a builder pick this provider model directly?".
     */
    source?: ResolvedSource;
    /**
     * Bedrock routing facts (see `domain/inference-profile.ts`). Both a catalog row
     * and a resolved model carry them, so the picker feed and the invoke path decide
     * the global-routing question from the same data.
     */
    region?: string;
    inferenceTypesSupported?: readonly string[];
    geoInferenceProfileId?: string;
    globalInferenceProfileId?: string;
    inferenceProfileRegion?: string;
}

/** Why a model is refused; `null` means it is allowed. */
export type PolicyRefusal =
    | 'MODEL_TRAINS_ON_INPUT'
    | 'GLOBAL_INFERENCE_NOT_ALLOWED'
    | 'MODEL_NOT_ALLOWED'
    | 'DIRECT_REFERENCE_NOT_ALLOWED';

/**
 * Whether a policy permits Bedrock calls through the global cross-Region profile.
 *
 * No policy reads as DENY, like training eligibility and for the same kind of reason:
 * it decides where customer media is processed. A tenant in eu-west-1 that never
 * configured anything must not find its videos analysed in another geography
 * because a model happens to offer only a global profile there.
 */
export function globalInferenceAllowed(policy: ModelPolicy | null): boolean {
    return policy?.allowGlobalCrossRegionInference === true;
}

/** True when this subject is a Bedrock model whose only route is the global profile. */
function needsGlobalRouting(subject: PolicySubject): boolean {
    if (subject.providerId !== 'bedrock' || !subject.region) return false;
    return routesGlobally({
        providerModelId: subject.providerModelId,
        region: subject.region,
        inferenceTypesSupported: subject.inferenceTypesSupported,
        geoInferenceProfileId: subject.geoInferenceProfileId,
        globalInferenceProfileId: subject.globalInferenceProfileId,
        inferenceProfileRegion: subject.inferenceProfileRegion,
    });
}

/** Whether the tenant requires every invocation to go through a named alias. */
export function namedAliasRequired(policy: ModelPolicy | null): boolean {
    return policy?.requireNamedAlias === true;
}

/**
 * Decide, without throwing, whether the policy permits a model.
 *
 * This is the single source of the decision; `validateModelPolicy` is a thin
 * throwing wrapper over it. It exists as a value-returning function so surfaces
 * that need to SHOW the answer — the `/selectable` picker feed, an admin preview
 * — can ask the same question the invoke path enforces, instead of re-deriving
 * the rules and drifting from them.
 *
 * Order matters and mirrors the enforcement path: the training check runs before
 * the `!policy || open` shortcut, because `open` is the default and an early
 * return there would leave training eligibility unenforced for exactly the
 * tenants who never configured anything.
 */
export function policyRefusal(policy: ModelPolicy | null, subject: PolicySubject): PolicyRefusal | null {
    if (subject.trainsOnInput === true && !trainingEligibilityAllowed(policy)) {
        return 'MODEL_TRAINS_ON_INPUT';
    }

    // Data residency, so it sits with the training check: BEFORE the open-mode
    // shortcut, because `open` is the default and an early return there would route
    // every unconfigured tenant's media through the global profile.
    if (needsGlobalRouting(subject) && !globalInferenceAllowed(policy)) {
        return 'GLOBAL_INFERENCE_NOT_ALLOWED';
    }

    const reachability = reachabilityRefusal(policy, subject);
    if (reachability) return reachability;

    // Governance, not reachability: refuses the WAY the model was chosen. Runs
    // LAST so that (a) a model that is blocked outright reports MODEL_NOT_ALLOWED
    // however it was referenced — the more actionable answer — and (b) a caller
    // that is exempt from this one check (`validateModelPolicy`'s
    // `allowDirectReference`) has provably passed every other check first. It is
    // not inside the open-mode shortcut: `open` is the default and must not
    // silently disable an explicitly-set flag.
    if (namedAliasRequired(policy) && (subject.source?.kind ?? 'direct') === 'direct') {
        return 'DIRECT_REFERENCE_NOT_ALLOWED';
    }

    return null;
}

/** The allow/block-list half of the decision; `null` when the model is reachable. */
function reachabilityRefusal(policy: ModelPolicy | null, subject: PolicySubject): PolicyRefusal | null {
    if (!policy || policy.mode === 'open') {
        return null;
    }

    const modelPattern = `${subject.providerId}/${subject.providerModelId}`;

    if (policy.mode === 'allowlist') {
        return policy.allowedModels.some((p) => globMatch(modelPattern, p))
            ? null
            : 'MODEL_NOT_ALLOWED';
    }

    if (policy.mode === 'blocklist') {
        return policy.blockedModels.some((p) => globMatch(modelPattern, p))
            ? 'MODEL_NOT_ALLOWED'
            : null;
    }

    return null;
}

/** Convenience boolean over `policyRefusal`. */
export function isAllowedByPolicy(policy: ModelPolicy | null, subject: PolicySubject): boolean {
    return policyRefusal(policy, subject) === null;
}

/**
 * Validate a resolved model against the tenant's model policy.
 *
 * - If policy is null or mode is `open` → no restriction, returns immediately.
 * - If mode is `allowlist` → throws unless model matches at least one pattern.
 * - If mode is `blocklist` → throws if model matches any pattern.
 *
 * This is a pure function — the caller is responsible for fetching the policy
 * from DynamoDB and passing it in.
 *
 * @param policy - The tenant's model policy (or null for no policy)
 * @param resolvedModel - The resolved model with providerId and providerModelId
 * @throws {ForbiddenError} `MODEL_TRAINS_ON_INPUT` or `MODEL_NOT_ALLOWED` on policy violation
 */
export interface ValidatePolicyOptions {
    /**
     * Skip the `requireNamedAlias` governance check. For administrative
     * diagnostics (`POST /models/test`) that address a raw provider model by
     * design; never for an invocation a workflow or user initiated.
     */
    allowDirectReference?: boolean;
}

export function validateModelPolicy(
    policy: ModelPolicy | null,
    resolvedModel: ResolvedModel,
    options: ValidatePolicyOptions = {},
): void {
    const refusal = policyRefusal(policy, resolvedModel);
    if (refusal === 'DIRECT_REFERENCE_NOT_ALLOWED' && options.allowDirectReference) {
        // The governance check is the LAST check in policyRefusal, so an exempt
        // direct reference has already passed training and allow/block.
        return;
    }
    if (refusal === null) return;

    if (refusal === 'MODEL_TRAINS_ON_INPUT') {
        throw new ForbiddenError(
            'MODEL_TRAINS_ON_INPUT',
            `Model ${resolvedModel.providerId}/${resolvedModel.providerModelId} is offered on a ` +
                `tier whose provider may train on the prompts and responses sent to it. This ` +
                `tenant has not permitted such models. A tenant administrator can allow them by ` +
                `setting allowTrainingEligibleModels on the model policy, or choose an equivalent ` +
                `model on the provider's standard tier.`,
        );
    }

    if (refusal === 'DIRECT_REFERENCE_NOT_ALLOWED') {
        throw new ForbiddenError(
            'DIRECT_REFERENCE_NOT_ALLOWED',
            `This tenant requires model invocations to go through a named alias; the direct ` +
                `reference ${resolvedModel.providerId}/${resolvedModel.providerModelId} was refused. ` +
                `Select an alias instead, or ask a tenant administrator to clear requireNamedAlias ` +
                `on the model policy.`,
        );
    }

    if (refusal === 'GLOBAL_INFERENCE_NOT_ALLOWED') {
        throw new ForbiddenError(
            'GLOBAL_INFERENCE_NOT_ALLOWED',
            `Model ${resolvedModel.providerId}/${resolvedModel.providerModelId} has no inference ` +
                `profile within the geography of ${resolvedModel.region}; Amazon Bedrock offers it ` +
                `here only through its global cross-Region profile, which may process requests in ` +
                `any commercial AWS Region. This tenant has not permitted that. A tenant ` +
                `administrator can allow it by setting allowGlobalCrossRegionInference on the model ` +
                `policy, or the deployment can call the model from a Region that offers a ` +
                `geographic profile.`,
        );
    }

    throw new ForbiddenError('MODEL_NOT_ALLOWED');
}
