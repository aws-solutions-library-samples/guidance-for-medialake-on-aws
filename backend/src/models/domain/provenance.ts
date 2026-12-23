/**
 * The provenance contract, Models-service side.
 *
 * `contracts/events/provenance.defs.schema.json` is the source of truth. The
 * Models service is where a model invocation is born, so it is the one place
 * that can snapshot WHAT WAS CALLED as it was at that moment: the prompt's id,
 * version, slug and display name, and the model's id, provider coordinate and
 * display name. Everything downstream (SDK, writer nodes, asset/entity owners,
 * the lineage graph) copies this snapshot into a `GenerationContribution`; none
 * of them look the names up again.
 *
 * Attestation (signing) is NOT implemented. What is implemented, and tested
 * against the frozen golden in `contracts/provenance/fixtures`, is the canonical
 * byte form a future signer and verifier agree on.
 */

import { createHash } from 'node:crypto';

export type ResourceKind =
    'prompt' | 'model' | 'pipeline' | 'node' | 'block' | 'connector' | 'agent' | 'provider';

/** `resourceSnapshot` — identity plus the display name AS IT IS NOW. */
export interface ResourceSnapshot {
    kind: ResourceKind;
    id: string;
    /** Display name at the moment of the snapshot; `''` when the owner has none. */
    nameAtWrite: string;
    /** Immutable version used, when the resource is versioned. */
    version?: number | string;
    /** Immutable machine coordinate: prompt slug, `providerId/providerModelId`, ... */
    coordinate?: string;
}

/**
 * What one invocation contributes to provenance — a `generationContribution`
 * minus the parts only the WRITER knows (`role`, `hops`, `sourceNodeRunId`,
 * `assurance`). Returned on the invoke response, persisted on the invocation
 * record and carried on `ModelInvoked`, so every consumer sees one shape.
 */
export interface GenerationSnapshot {
    invocationId: string;
    invokedAt: string;
    model: ResourceSnapshot;
    prompt?: ResourceSnapshot;
    enforcementMode?: string;
}

export interface GenerationSnapshotInput {
    invocationId: string;
    invokedAt?: string;
    model: {
        modelId: string;
        providerId: string;
        providerModelId: string;
        displayName?: string | null;
    };
    prompt?: {
        promptId: string;
        /** The semantic version compiled (prompts v3). */
        version: string;
        name?: string | null;
        slug?: string | null;
    } | null;
    enforcementMode?: string | null;
}

export function modelSnapshot(model: GenerationSnapshotInput['model']): ResourceSnapshot {
    return {
        kind: 'model',
        id: model.modelId,
        coordinate: `${model.providerId}/${model.providerModelId}`,
        nameAtWrite: model.displayName ?? '',
    };
}

export function promptSnapshot(
    prompt: NonNullable<GenerationSnapshotInput['prompt']>,
): ResourceSnapshot {
    const out: ResourceSnapshot = {
        kind: 'prompt',
        id: prompt.promptId,
        version: prompt.version,
        nameAtWrite: prompt.name ?? '',
    };
    if (prompt.slug) out.coordinate = prompt.slug;
    return out;
}

export function generationSnapshot(input: GenerationSnapshotInput): GenerationSnapshot {
    const out: GenerationSnapshot = {
        invocationId: input.invocationId,
        invokedAt: input.invokedAt ?? new Date().toISOString(),
        model: modelSnapshot(input.model),
    };
    if (input.prompt && input.prompt.promptId) out.prompt = promptSnapshot(input.prompt);
    if (input.enforcementMode) out.enforcementMode = input.enforcementMode;
    return out;
}

// ---------------------------------------------------------------------------
// Inline prompts and generation parameters (contract `inlinePrompt`, `parameters`)
// ---------------------------------------------------------------------------

/** Characters of a free-text prompt kept on a stamp (contract `inlinePrompt.text`). */
export const INLINE_PROMPT_MAX_CHARS = 4096;
/** Serialized size cap of a contribution's `parameters` (contract: 4 KiB). */
export const PARAMETERS_MAX_BYTES = 4096;

/**
 * A free-text prompt no Prompt Service prompt owns — a generation job's `prompt`.
 * `id` is `sha256:` of the FULL text (UTF-8) so identical prompts converge on one
 * identity; the stored text is capped and `truncated` says so.
 */
export interface InlinePrompt {
    id: string;
    text: string;
    length: number;
    truncated?: boolean;
}

export function inlinePrompt(text: unknown): InlinePrompt | undefined {
    if (typeof text !== 'string' || text.trim() === '') return undefined;
    const out: InlinePrompt = {
        id: `sha256:${createHash('sha256').update(text, 'utf8').digest('hex')}`,
        // Characters, not UTF-16 code units: slice by code point so a cap never
        // splits a surrogate pair into an invalid string.
        text: Array.from(text).slice(0, INLINE_PROMPT_MAX_CHARS).join(''),
        length: Array.from(text).length,
    };
    if (out.length > INLINE_PROMPT_MAX_CHARS) out.truncated = true;
    return out;
}

const SECRET_KEY =
    /(secret|token|password|passwd|credential|api[_-]?key|authorization|auth|signature|cookie|session)/i;
const PROMPT_KEYS = new Set(['prompt', 'text', 'inputtext', 'input_text']);
const SECRET_VALUE =
    /(x-amz-(signature|credential|security-token)|[?&](sig|signature|token|key)=|^data:)/i;

type Scalar = string | number | boolean | null;
export type GenerationParameters = Record<string, Scalar | Scalar[]>;

function scalarOk(value: unknown): value is Scalar {
    if (value === null || typeof value === 'boolean') return true;
    if (typeof value === 'number') return Number.isFinite(value);
    return typeof value === 'string' && !SECRET_VALUE.test(value);
}

/**
 * The generation parameters worth recording, with nothing that grants access.
 *
 * Scalars and arrays of scalars only (nested objects are provider envelopes or
 * inline media); never a key that names a credential, never the prompt (it is
 * `inlinePrompt`), never a presigned/credentialed URL or `data:` URI. Keys are
 * added in sorted order until the serialized object would exceed
 * {@link PARAMETERS_MAX_BYTES}, so the record is bounded and deterministic.
 * The asset owner re-applies the same rules; this is the writer's half.
 */
export function sanitizeParameters(raw: unknown): GenerationParameters | undefined {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
    const out: GenerationParameters = {};
    for (const key of Object.keys(raw).sort()) {
        if (!key.trim() || SECRET_KEY.test(key) || PROMPT_KEYS.has(key.toLowerCase())) continue;
        const value = (raw as Record<string, unknown>)[key];
        let kept: Scalar | Scalar[];
        if (Array.isArray(value)) {
            if (!value.every((v) => !Array.isArray(v) && scalarOk(v))) continue;
            kept = value as Scalar[];
        } else if (scalarOk(value)) {
            kept = value;
        } else {
            continue;
        }
        const candidate = { ...out, [key]: kept };
        if (Buffer.byteLength(JSON.stringify(candidate), 'utf8') > PARAMETERS_MAX_BYTES) continue;
        out[key] = kept;
    }
    return Object.keys(out).length > 0 ? out : undefined;
}

/** `generationContribution` as a writer sends it to an owner. */
export interface GenerationContribution {
    role: string;
    invocationId: string;
    model: ResourceSnapshot;
    provider?: ResourceSnapshot;
    prompt?: ResourceSnapshot;
    inlinePrompt?: InlinePrompt;
    parameters?: GenerationParameters;
    invokedAt?: string;
    hops?: number;
    assurance: 'asserted';
}

// ---------------------------------------------------------------------------
// Attestation canonical form (frozen; no signing here)
// ---------------------------------------------------------------------------

/** Exactly the `attestationPayload` members. Nothing else is ever signed. */
export const ATTESTATION_FIELDS = [
    'tenantId',
    'invocationId',
    'promptId',
    'promptVersion',
    'providerId',
    'providerModelId',
    'executionId',
    'nodeRunId',
    'invokedAt',
] as const;

const ATTESTATION_REQUIRED = [
    'tenantId',
    'invocationId',
    'providerId',
    'providerModelId',
    'invokedAt',
] as const;

export interface AttestationPayload {
    tenantId: string;
    invocationId: string;
    promptId?: string;
    promptVersion?: string;
    providerId: string;
    providerModelId: string;
    executionId?: string;
    nodeRunId?: string;
    invokedAt: string;
}

/** Build the payload with optional members OMITTED, never `null`. */
export function attestationPayload(input: {
    tenantId: string;
    invocationId: string;
    providerId: string;
    providerModelId: string;
    invokedAt: string;
    promptId?: string | null;
    promptVersion?: string | null;
    executionId?: string | null;
    nodeRunId?: string | null;
}): AttestationPayload {
    const out: AttestationPayload = {
        tenantId: input.tenantId,
        invocationId: input.invocationId,
        providerId: input.providerId,
        providerModelId: input.providerModelId,
        invokedAt: input.invokedAt,
    };
    if (input.promptId) out.promptId = input.promptId;
    if (input.promptVersion !== undefined && input.promptVersion !== null) {
        out.promptVersion = input.promptVersion;
    }
    if (input.executionId) out.executionId = input.executionId;
    if (input.nodeRunId) out.nodeRunId = input.nodeRunId;
    return out;
}

/**
 * RFC 8785 canonical JSON of an `attestationPayload`, as UTF-8 bytes.
 *
 * The payload is flat with string and integer members only, so JCS reduces to:
 * members sorted by UTF-16 code unit, no whitespace, integers without exponent
 * or fraction. Refuses unknown members, `null`/`undefined` values and
 * non-integer numbers rather than guessing — both sides must produce identical
 * bytes, and the golden fixture is the contract.
 */
export function canonicalAttestationBytes(payload: Record<string, unknown>): Uint8Array {
    const known = new Set<string>(ATTESTATION_FIELDS);
    const unknown = Object.keys(payload).filter((k) => !known.has(k));
    if (unknown.length) {
        throw new Error(`attestation payload has unsigned members: ${unknown.sort().join(',')}`);
    }
    const missing = ATTESTATION_REQUIRED.filter((k) => !(k in payload));
    if (missing.length) {
        throw new Error(`attestation payload missing required members: ${missing.join(',')}`);
    }
    const keys = Object.keys(payload).sort();
    const parts: string[] = [];
    for (const key of keys) {
        const value = payload[key];
        if (value === null || value === undefined) {
            throw new Error(`attestation payload member ${key} is null; omit it instead`);
        }
        if (typeof value === 'string') {
            parts.push(`${JSON.stringify(key)}:${JSON.stringify(value)}`);
        } else if (typeof value === 'number' && Number.isInteger(value)) {
            parts.push(`${JSON.stringify(key)}:${value}`);
        } else {
            throw new TypeError(`attestation payload member ${key} must be a string or integer`);
        }
    }
    return new TextEncoder().encode(`{${parts.join(',')}}`);
}
