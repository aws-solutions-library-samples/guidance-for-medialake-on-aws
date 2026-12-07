/**
 * Generation contributions — carried node to node, written as a LIST at the write.
 *
 * Parity with `medialake_node_core.provenance` (Python); see that module's
 * docstring for the full rationale. Every node-IO envelope (`output.json`) has a
 * `generation` list of **contributions** (`contracts/events/provenance.defs.schema.json`
 * `generationContribution`): one per model invocation whose output is in the
 * payload, each carrying the Models service's snapshot of what was called and
 * where in the run the call happened (`hops`, `sourceStep`, `sourceNodeRunId`).
 *
 * What a node's output carries is decided by its manifest `lineage.outputPolicy`
 * (`outputGeneration`): `auto` (own calls, else inputs' one hop further),
 * `append` (own and inputs'), `pass_through` (inputs' only), `none`.
 *
 * A node fed by several inputs carries the UNION and the writer records every
 * contribution that reached it (`resolveContributions`). No "ambiguous → nothing".
 */

export const MAX_ENVELOPE_GENERATION = 16;
export const ENVELOPE_KEY = "generation";
export const ENVELOPE_TRUNCATED_KEY = "generation_truncated";
export const ASSURANCE_ASSERTED = "asserted";

export type OutputPolicy = "auto" | "append" | "pass_through" | "none";
export const OUTPUT_POLICIES: ReadonlySet<string> = new Set(["auto", "append", "pass_through", "none"]);

export interface ResourceSnapshot {
    kind: string;
    id: string;
    nameAtWrite: string;
    version?: number | string;
    coordinate?: string;
}

export interface Contribution {
    role: string;
    invocationId: string;
    model: ResourceSnapshot;
    assurance: "asserted" | "attested";
    prompt?: ResourceSnapshot;
    promptAlias?: string;
    enforcementMode?: string;
    invokedAt?: string;
    sourceStep?: string;
    sourceNodeRunId?: string;
    hops?: number;
    attestation?: Record<string, unknown>;
}

/** The inputs a node received, as the envelope reader exposes them. */
export interface LineageInput {
    data?: unknown;
    generation?: unknown[];
    generation_truncated?: boolean;
    inputs?: Record<string, LineageInput>;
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

function nonEmpty(value: unknown): string | undefined {
    return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function snapshot(raw: unknown, kind: string): ResourceSnapshot | undefined {
    if (!isRecord(raw)) return undefined;
    const id = nonEmpty(raw.id);
    if (!id) return undefined;
    const out: ResourceSnapshot = { kind, id, nameAtWrite: typeof raw.nameAtWrite === "string" ? raw.nameAtWrite : "" };
    const version = raw.version;
    if (typeof version === "number" && Number.isInteger(version)) out.version = version;
    else if (typeof version === "string" && version.trim()) {
        const n = asInt(version);
        out.version = n !== undefined ? n : version.trim();
    }
    const coordinate = nonEmpty(raw.coordinate);
    if (coordinate) out.coordinate = coordinate;
    return out;
}

/** A contract-shaped contribution from a stored/envelope record, or undefined. */
export function normalizeContribution(raw: unknown): Contribution | undefined {
    if (!isRecord(raw)) return undefined;
    const invocationId = nonEmpty(raw.invocationId) ?? nonEmpty(raw.invocation_id);
    const model = snapshot(raw.model, "model");
    if (!invocationId || !model) return undefined;
    const out: Contribution = {
        role: nonEmpty(raw.role) ?? "generation",
        invocationId,
        model,
        assurance: ASSURANCE_ASSERTED,
    };
    const prompt = snapshot(raw.prompt, "prompt");
    if (prompt) out.prompt = prompt;
    for (const key of ["enforcementMode", "invokedAt", "sourceStep", "sourceNodeRunId", "promptAlias"] as const) {
        const value = nonEmpty(raw[key]);
        if (value) out[key] = value;
    }
    const hops = asInt(raw.hops);
    if (hops !== undefined && hops >= 0) out.hops = hops;
    const attestation = raw.attestation;
    if (isRecord(attestation) && attestation.scheme && attestation.signature) {
        out.attestation = { ...attestation };
        out.assurance = raw.assurance === "attested" ? "attested" : ASSURANCE_ASSERTED;
    }
    return out;
}

/**
 * A contribution from a Models service invoke/embed/job result. Reads the
 * service's `generation` snapshot; falls back to `provider` + `diagnostics`
 * (identities only, empty names) for a result that predates it.
 */
export function contributionFromResult(
    result: unknown,
    opts: { role: string; promptId?: string; promptAlias?: string },
): Contribution | undefined {
    if (!isRecord(result)) return undefined;
    const generation = result.generation;
    if (isRecord(generation)) {
        const contribution = normalizeContribution({ ...generation, role: opts.role });
        if (contribution) {
            if (opts.promptAlias && contribution.prompt) contribution.promptAlias = String(opts.promptAlias);
            contribution.hops = 0;
            return contribution;
        }
    }
    const provider = isRecord(result.provider) ? result.provider : {};
    const diagnostics = isRecord(result.diagnostics) ? result.diagnostics : {};
    const invocationId = nonEmpty(diagnostics.invocationId);
    const providerId = nonEmpty(provider.id) ?? nonEmpty(provider.providerId);
    const modelId = nonEmpty(provider.modelId) ?? nonEmpty(provider.providerModelId);
    if (!invocationId || !modelId) return undefined;
    const raw: Loose = {
        role: opts.role,
        invocationId,
        model: { id: modelId, coordinate: providerId ? `${providerId}/${modelId}` : modelId },
        enforcementMode: diagnostics.enforcementMode,
        hops: 0,
    };
    if (opts.promptId) raw.prompt = { id: opts.promptId, version: diagnostics.promptVersion };
    const contribution = normalizeContribution(raw);
    if (contribution && opts.promptAlias && contribution.prompt) contribution.promptAlias = String(opts.promptAlias);
    return contribution;
}

/** Contributions a payload carries explicitly (`generation` dict or list), one hop further. */
export function contributionsFromPayload(data: unknown, hops = 1): Contribution[] {
    if (!isRecord(data)) return [];
    const raw = data[ENVELOPE_KEY];
    const found: Contribution[] = [];
    if (isRecord(raw)) {
        const one = normalizeContribution({ ...raw, role: raw.role ?? "generation" });
        if (one) found.push(one);
    } else if (Array.isArray(raw)) {
        for (const item of raw) {
            const one = normalizeContribution(item);
            if (one) found.push(one);
        }
    }
    for (const c of found) c.hops = (c.hops ?? 0) + hops;
    return found;
}

function dedupe(contributions: Contribution[]): Contribution[] {
    const seen = new Set<string>();
    const out: Contribution[] = [];
    for (const c of contributions) {
        if (seen.has(c.invocationId)) continue;
        seen.add(c.invocationId);
        out.push(c);
    }
    return out;
}

/** `[contributions, truncated]` carried on a node-IO envelope. */
export function envelopeGeneration(envelope: unknown): [Contribution[], boolean] {
    if (!isRecord(envelope)) return [[], false];
    const raw = envelope[ENVELOPE_KEY];
    const records = Array.isArray(raw)
        ? raw.map((x) => normalizeContribution(x)).filter((x): x is Contribution => x !== undefined)
        : [];
    return [records, Boolean(envelope[ENVELOPE_TRUNCATED_KEY])];
}

function* inputGenerations(inputs: LineageInput | undefined): Generator<[unknown[], boolean]> {
    if (!inputs) return;
    const fanIn = inputs.inputs;
    if (fanIn && isRecord(fanIn) && Object.keys(fanIn).length > 0) {
        for (const upstream of Object.values(fanIn)) {
            yield [[...(upstream.generation ?? [])], Boolean(upstream.generation_truncated)];
        }
    } else if (inputs.generation && inputs.generation.length > 0) {
        yield [[...inputs.generation], Boolean(inputs.generation_truncated)];
    }
}

function inherited(inputs: LineageInput | undefined): [Contribution[], boolean] {
    const records: Contribution[] = [];
    let truncated = false;
    for (const [recordsIn, truncatedIn] of inputGenerations(inputs)) {
        truncated = truncated || truncatedIn;
        for (const raw of recordsIn) {
            const c = normalizeContribution(raw);
            if (!c) continue;
            c.hops = (c.hops ?? 0) + 1;
            records.push(c);
        }
    }
    return [dedupe(records), truncated];
}

function own(
    modelInvocations: unknown[] | undefined,
    stepName: string | undefined,
    nodeRunId: string | undefined,
): Contribution[] {
    const out: Contribution[] = [];
    for (const raw of modelInvocations ?? []) {
        const c = normalizeContribution(raw);
        if (!c) continue;
        c.hops = 0;
        if (stepName) c.sourceStep = stepName;
        if (nodeRunId) c.sourceNodeRunId = nodeRunId;
        out.push(c);
    }
    return dedupe(out);
}

/** The `generation` a node's output envelope carries, under `policy`. */
export function outputGeneration(opts: {
    modelInvocations: unknown[] | undefined;
    inputs: LineageInput | undefined;
    stepName?: string;
    nodeRunId?: string;
    policy?: string;
}): [Contribution[], boolean] {
    const policy: OutputPolicy = OUTPUT_POLICIES.has(opts.policy ?? "") ? (opts.policy as OutputPolicy) : "auto";
    if (policy === "none") return [[], false];
    const mine = own(opts.modelInvocations, opts.stepName, opts.nodeRunId);
    let records: Contribution[];
    let truncated = false;
    if (policy === "pass_through" || (policy === "auto" && mine.length === 0)) {
        [records, truncated] = inherited(opts.inputs);
    } else if (policy === "append") {
        const [more, t] = inherited(opts.inputs);
        truncated = t;
        records = dedupe([...mine, ...more]);
    } else {
        records = mine;
    }
    if (records.length > MAX_ENVELOPE_GENERATION) return [records.slice(0, MAX_ENVELOPE_GENERATION), true];
    return [records, truncated];
}

/** `[contributions, truncated]` to record for a value written from `data`. */
export function resolveContributions(
    data: unknown,
    opts: {
        inputs?: LineageInput;
        ctx?: { model_invocations?: unknown[]; step_name?: string; node_run_id?: string };
    } = {},
): [Contribution[], boolean] {
    const [records, truncated] = inherited(opts.inputs);
    records.push(...contributionsFromPayload(data, 1));
    const primary = opts.inputs?.data;
    if (primary !== undefined && primary !== data) records.push(...contributionsFromPayload(primary, 1));
    for (const [alias, upstream] of Object.entries(opts.inputs?.inputs ?? {})) {
        for (const c of contributionsFromPayload(upstream.data, 1)) {
            c.sourceStep ??= alias;
            records.push(c);
        }
    }
    records.push(...own(opts.ctx?.model_invocations, opts.ctx?.step_name || undefined, opts.ctx?.node_run_id || undefined));
    const unique = dedupe(records);
    if (unique.length > MAX_ENVELOPE_GENERATION) return [unique.slice(0, MAX_ENVELOPE_GENERATION), true];
    return [unique, truncated];
}
