/**
 * Business rule validators for the AI Model Service.
 *
 * Pure TypeScript — NO AWS SDK imports.
 * These validators enforce domain rules for model IDs, temperature,
 * maxTokens, provider types, and status lifecycle transitions.
 *
 */

import type { ModelStatus, ProviderType } from './models.js';

// ─── Constants ────────────────────────────────────────────────────────

/** Model ID: 1-64 lowercase alphanumeric + hyphens */
const MODEL_ID_REGEX = /^[a-z0-9-]{1,64}$/;

/** Temperature range: 0.0 – 2.0 */
const TEMPERATURE_MIN = 0.0;
const TEMPERATURE_MAX = 2.0;

/** MaxTokens range: 1 – 1,000,000 */
const MAX_TOKENS_MIN = 1;
const MAX_TOKENS_MAX = 1_000_000;

/** Supported provider types */
const VALID_PROVIDER_TYPES: ReadonlySet<string> = new Set<ProviderType>([
    'bedrock',
    'fireworks',
    'fal',
    'meta',
    'twelvelabs',
    'higgsfield',
    'elevenlabs',
    'audioshake',
    'huggingface',
    'aws-transcribe',
    'custom',
    'internal',
]);

/**
 * Valid status transitions — lifecycle is strictly forward:
 * active → preview → deprecated → removed
 *
 * Status Lifecycle Monotonicity
 */
const VALID_TRANSITIONS: Record<ModelStatus, readonly ModelStatus[]> = {
    active: ['preview', 'deprecated', 'removed'],
    preview: ['deprecated', 'removed'],
    deprecated: ['removed'],
    removed: [],
};

// ─── Validation Result ────────────────────────────────────────────────

export interface ValidationError {
    field: string;
    message: string;
}

export interface ValidationResult {
    valid: boolean;
    errors: ValidationError[];
}

function ok(): ValidationResult {
    return { valid: true, errors: [] };
}

function fail(field: string, message: string): ValidationResult {
    return { valid: false, errors: [{ field, message }] };
}

// ─── Validators ───────────────────────────────────────────────────────

/**
 * Validate model ID format: 1-64 chars matching [a-z0-9-].
 *
 */
export function validateModelId(modelId: string): ValidationResult {
    if (!modelId || typeof modelId !== 'string') {
        return fail('model.modelId', 'Model ID is required');
    }
    if (!MODEL_ID_REGEX.test(modelId)) {
        return fail(
            'model.modelId',
            'Must be 1-64 characters: lowercase letters, digits, hyphens',
        );
    }
    return ok();
}

/**
 * Validate temperature is within range [0.0, 2.0].
 *
 */
export function validateTemperature(temperature: number): ValidationResult {
    if (typeof temperature !== 'number' || Number.isNaN(temperature)) {
        return fail('temperature', 'Temperature must be a number');
    }
    if (temperature < TEMPERATURE_MIN || temperature > TEMPERATURE_MAX) {
        return fail(
            'temperature',
            `Temperature must be between ${TEMPERATURE_MIN} and ${TEMPERATURE_MAX}`,
        );
    }
    return ok();
}

/**
 * Validate maxTokens is within range [1, 1,000,000].
 *
 */
export function validateMaxTokens(maxTokens: number): ValidationResult {
    if (typeof maxTokens !== 'number' || Number.isNaN(maxTokens)) {
        return fail('maxTokens', 'maxTokens must be a number');
    }
    if (!Number.isInteger(maxTokens)) {
        return fail('maxTokens', 'maxTokens must be an integer');
    }
    if (maxTokens < MAX_TOKENS_MIN || maxTokens > MAX_TOKENS_MAX) {
        return fail(
            'maxTokens',
            `maxTokens must be between ${MAX_TOKENS_MIN} and ${MAX_TOKENS_MAX}`,
        );
    }
    return ok();
}

/**
 * Validate provider type is one of the supported types.
 *
 * Returns 422 PROVIDER_TYPE_NOT_SUPPORTED for anything outside
 * {@link VALID_PROVIDER_TYPES}. (`fal` IS supported — it was listed as
 * unsupported here while being present in the allow-set, so the rejection
 * message advertised the wrong set.)
 *
 */
export function validateProviderType(providerType: string): ValidationResult {
    if (!VALID_PROVIDER_TYPES.has(providerType)) {
        return fail(
            'providerType',
            `Unsupported provider type '${providerType}'. Supported: ${[...VALID_PROVIDER_TYPES].join(', ')}`,
        );
    }
    return ok();
}

/**
 * Validate a model status transition.
 * Returns true if the transition from `current` to `target` is allowed.
 *
 * Lifecycle: active → preview → deprecated → removed (strictly forward, no backward).
 * Same-status transitions are allowed (no-op).
 *
 * Status Lifecycle Monotonicity
 */
export function validateStatusTransition(
    current: ModelStatus,
    target: ModelStatus,
): boolean {
    if (current === target) return true;
    const allowed = VALID_TRANSITIONS[current];
    return allowed.includes(target);
}

/**
 * Validate route priorities are unique within a router.
 * Returns duplicate priority values if any.
 */
export function validateRoutePriorities(priorities: number[]): number[] {
    const seen = new Set<number>();
    const duplicates: number[] = [];
    for (const p of priorities) {
        if (seen.has(p)) {
            duplicates.push(p);
        }
        seen.add(p);
    }
    return duplicates;
}

/**
 * Determine whether a set of routes represents a passthrough alias:
 * exactly one route with no conditions.
 */
export function isPassthrough(routes: ReadonlyArray<{ conditions?: unknown }>): boolean {
    return routes.length === 1 && routes[0]?.conditions == null;
}

/**
 * Validate an alias id format (same rules as model id: 1-64 [a-z0-9-]).
 */
export function validateAliasId(aliasId: string): ValidationResult {
    const result = validateModelId(aliasId);
    if (result.valid) return result;
    return fail('alias.aliasId', result.errors[0]?.message ?? 'Invalid alias id');
}

/**
 * Validate the shape of an alias's routes.
 * - At least one route is required.
 * - Single route ⇒ passthrough (conditions optional/ignored).
 * - Multiple routes ⇒ every route must carry conditions with a unique numeric priority.
 */
export function validateAliasRoutes(
    routes: ReadonlyArray<{ conditions?: { priority?: number } }>,
): ValidationResult {
    if (!Array.isArray(routes) || routes.length === 0) {
        return fail('routes', 'An alias must have at least one route');
    }
    if (routes.length === 1) {
        return ok();
    }
    const priorities: number[] = [];
    for (let i = 0; i < routes.length; i++) {
        const priority = routes[i]?.conditions?.priority;
        if (typeof priority !== 'number' || Number.isNaN(priority)) {
            return fail(
                `routes[${i}].conditions.priority`,
                'Multi-route aliases require conditions with a numeric priority on every route',
            );
        }
        priorities.push(priority);
    }
    const duplicates = validateRoutePriorities(priorities);
    if (duplicates.length > 0) {
        return fail('routes', `Duplicate route priorities: ${duplicates.join(', ')}`);
    }
    return ok();
}

// ─── Re-exports for convenience ───────────────────────────────────────

export {
    MODEL_ID_REGEX,
    TEMPERATURE_MIN,
    TEMPERATURE_MAX,
    MAX_TOKENS_MIN,
    MAX_TOKENS_MAX,
    VALID_PROVIDER_TYPES,
    VALID_TRANSITIONS,
};
