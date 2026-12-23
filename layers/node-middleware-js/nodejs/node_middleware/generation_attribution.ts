/**
 * Legacy single-`generatedBy` view over `./provenance.ts`.
 *
 * Writer nodes on the 2.x line record ONE prompt/model block per value. The
 * platform now records a LIST of contributions; this module projects that list
 * back onto the single block those nodes expect: exactly one contribution → that
 * block, several → undefined (never a guess). New nodes use
 * `resolveContributions` from `./provenance.ts`.
 */

import {
    MAX_ENVELOPE_GENERATION,
    contributionFromResult,
    envelopeGeneration,
    normalizeContribution,
    outputGeneration,
    resolveContributions,
    type Contribution,
    type LineageInput,
} from "./provenance.ts";

export { MAX_ENVELOPE_GENERATION, envelopeGeneration, outputGeneration };
export type { LineageInput };
/** @deprecated the envelope now carries `Contribution`s. */
export type GenerationRecord = Contribution;

export interface GeneratedBy {
    promptId?: string;
    /** The prompt's semantic version. */
    promptVersion?: string;
    promptAlias?: string;
    providerId?: string;
    modelId?: string;
    enforcementMode?: string;
    invocationId?: string;
    hops?: number;
    sourceStep?: string;
    sourceNodeRunId?: string;
}

type Loose = Record<string, unknown>;

function isRecord(value: unknown): value is Loose {
    return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asInt(value: unknown): number | undefined {
    if (typeof value === "boolean") return undefined;
    if (typeof value === "number" && Number.isInteger(value)) return value;
    if (typeof value === "string" && /^\s*\d+\s*$/.test(value)) return Number(value.trim());
    return undefined;
}

/** The legacy camelCase block for ONE contribution. */
export function contributionToGeneratedBy(contribution: Contribution | undefined): GeneratedBy | undefined {
    if (!contribution) return undefined;
    const out: GeneratedBy = {};
    if (contribution.prompt?.id) {
        out.promptId = contribution.prompt.id;
        const version = contribution.prompt.version;
        if (typeof version === "string" && version.trim()) out.promptVersion = version.trim();
        else if (typeof version === "number") out.promptVersion = String(version);
    }
    if (contribution.promptAlias) out.promptAlias = contribution.promptAlias;
    const coordinate = contribution.model.coordinate ?? "";
    const slash = coordinate.indexOf("/");
    if (slash > 0) {
        out.providerId = coordinate.slice(0, slash);
        out.modelId = coordinate.slice(slash + 1);
    } else if (contribution.model.id) {
        out.modelId = contribution.model.id;
    }
    for (const key of ["enforcementMode", "invocationId", "sourceStep", "sourceNodeRunId"] as const) {
        if (contribution[key]) out[key] = contribution[key];
    }
    if (typeof contribution.hops === "number") out.hops = contribution.hops;
    return out.promptId || out.modelId ? out : undefined;
}

const WIRE_KEYS: Array<[string, keyof GeneratedBy]> = [
    ["prompt_id", "promptId"],
    ["prompt_version", "promptVersion"],
    ["prompt_alias", "promptAlias"],
    ["provider_id", "providerId"],
    ["model_id", "modelId"],
    ["enforcement_mode", "enforcementMode"],
    ["invocation_id", "invocationId"],
    ["hops", "hops"],
    ["source_step", "sourceStep"],
    ["source_node_run_id", "sourceNodeRunId"],
];
const INT_KEYS = new Set<keyof GeneratedBy>(["hops"]);

/** Normalise a legacy attribution block (either spelling) to camelCase. */
export function toWireGeneratedBy(block: unknown): GeneratedBy | undefined {
    if (!isRecord(block)) return undefined;
    if (block.invocationId && isRecord(block.model)) {
        return contributionToGeneratedBy(normalizeContribution(block));
    }
    const out: GeneratedBy = {};
    for (const [snake, camel] of WIRE_KEYS) {
        const value = block[camel] ?? block[snake];
        if (value === undefined || value === null || value === "" || isRecord(value) || Array.isArray(value)) continue;
        if (INT_KEYS.has(camel)) {
            const n = asInt(value);
            if (n !== undefined) (out as Loose)[camel] = n;
        } else {
            (out as Loose)[camel] = String(value);
        }
    }
    return out.promptId || out.modelId ? out : undefined;
}

export function attributionFromPayload(data: unknown, hops = 1): GeneratedBy | undefined {
    if (!isRecord(data)) return undefined;
    const explicit = toWireGeneratedBy(data.generatedBy ?? data.generated_by);
    if (explicit) {
        explicit.hops = typeof explicit.hops === "number" ? explicit.hops + hops : hops;
        return explicit;
    }
    const generation = data.generation;
    if (isRecord(generation)) {
        const block = contributionToGeneratedBy(
            contributionFromResult(data, { role: String(generation.role ?? "generation") }),
        );
        if (block) {
            block.hops = hops;
            return block;
        }
    }
    return undefined;
}

/** ONE block when exactly one contribution reaches the write, else undefined. */
export function resolveGeneratedBy(
    data: unknown,
    opts: { inputs?: LineageInput; ctx?: { model_invocations?: unknown[]; step_name?: string; node_run_id?: string } } = {},
): GeneratedBy | undefined {
    const [contributions, truncated] = resolveContributions(data, opts);
    if (!truncated && contributions.length === 1) return contributionToGeneratedBy(contributions[0]);
    if (!truncated && contributions.length === 0) return attributionFromPayload(data, 1);
    return undefined;
}
