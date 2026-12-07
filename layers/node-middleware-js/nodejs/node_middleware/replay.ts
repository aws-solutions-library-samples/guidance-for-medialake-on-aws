/**
 * Step replay (reuse) bookkeeping — peer of Python's `medialake_node_core/replay.py`.
 *
 * A deterministic node (`allow_reuse`) that already ran with the same identity
 * — tenant, environment, asset and its content anchor (an input checksum, else
 * the run subject's content hash), node version and code digest, resolved config
 * digest, declared-inputs digest — is not run again: its outputs attach BY
 * REFERENCE to the earlier run's artifacts. The compiled ASL gives every
 * reuse-eligible Task a `replay` block, and the middleware decides here:
 *
 * 1. computes the same step identity (`buildStepIdentity`) — BYTE-identical to
 *    Python's, because it keys a shared DynamoDB pointer. `replay.test.mjs`
 *    checks the JS key against the Python implementation on golden inputs;
 * 2. re-checks the pointer just before running (`defensiveRecheck`) — the race
 *    where a pointer appeared after the ASL check. A hit skips the handler;
 * 3. on success, writes the reference-form step manifest and advances the
 *    pointer forward-only (`writeStepManifest`, `advanceReplayPointer`). Failed
 *    steps write a FAILED manifest and never advance the pointer.
 *
 * Everything FAILS OPEN: an error in the re-check means "execute"; an error in
 * the manifest/pointer writes is logged and dropped.
 */

import { declaredInputSetDigest, dropEphemeral, normalizeInlineInput, sha256Digest } from "./canonical_json.ts";
import { currentLogger } from "./run_context.ts";
import type { NodeContext } from "./node_context.ts";
import { redactSecretValues } from "./secrets.ts";

const POINTER_SK_PREFIX = "REPLAY#STEP#";

/** The identity components for one invocation. */
export interface StepReplayIdentity {
    tenantId: string;
    environment: string;
    assetId: string;
    /** `CRC64NVME:{value}`, verbatim. */
    inputChecksum: string;
    stepName: string;
    nodeId: string;
    nodeVersion: string;
    codePackageDigest: string;
    resolvedConfigDigest: string;
    declaredInputSetDigest: string;
    runtime: string;
    handlerIdentity: string;
    allowReuse: boolean;
}

/** A re-check hit — the historical output to attach by reference. */
export interface ReplayHit {
    stepManifestUri: string;
    executionId: string;
    nodeRunId: string;
    artifacts: Record<string, string>;
    data: Record<string, unknown>;
    generation: Array<Record<string, unknown>>;
    generationTruncated: boolean;
}

/** The two DynamoDB operations replay needs. Injectable for tests. */
export interface ReplayTable {
    getItem(key: { PK: string; SK: string }): Promise<Record<string, unknown> | undefined>;
    updateItem(params: {
        Key: { PK: string; SK: string };
        UpdateExpression: string;
        ConditionExpression: string;
        ExpressionAttributeNames: Record<string, string>;
        ExpressionAttributeValues: Record<string, unknown>;
    }): Promise<void>;
}

let tableOverride: ReplayTable | null | undefined;
let sdkTable: ReplayTable | null | undefined;

/** Inject a table (tests); `undefined` restores the SDK-backed one, `null` disables. */
export function setReplayTable(table: ReplayTable | null | undefined): void {
    tableOverride = table;
}

async function getTable(): Promise<ReplayTable | null> {
    if (tableOverride !== undefined) return tableOverride;
    if (sdkTable !== undefined) return sdkTable;
    const tableName = process.env.EXECUTIONS_TABLE ?? "";
    if (!tableName) return null;
    const { DynamoDBClient } = await import("@aws-sdk/client-dynamodb");
    const { DynamoDBDocumentClient, GetCommand, UpdateCommand } = await import("@aws-sdk/lib-dynamodb");
    const doc = DynamoDBDocumentClient.from(new DynamoDBClient({}));
    sdkTable = {
        async getItem(key) {
            const resp = await doc.send(new GetCommand({ TableName: tableName, Key: key }));
            return resp.Item as Record<string, unknown> | undefined;
        },
        async updateItem(params) {
            await doc.send(new UpdateCommand({ TableName: tableName, ...params }));
        },
    };
    return sdkTable;
}

/**
 * The invocation's replay identity, or null when the step is structurally
 * non-reusable: no `allow_reuse`, no code digest, or no verbatim checksum —
 * reuse is never decided against an absent checksum.
 *
 * @throws Error when ENVIRONMENT is unset: it partitions the pointer keyspace,
 *   and a default would file pointers from other environments into one.
 */
/** `[assetId, inputChecksum]` from a resolved subject, or `["", ""]`. Peer of Python's `subject_anchor`. */
export function subjectAnchor(subject: { assetId?: string; contentHash?: string | null } | null | undefined): [string, string] {
    const assetId = String(subject?.assetId ?? "");
    const contentHash = String(subject?.contentHash ?? "");
    if (!assetId || !contentHash) return ["", ""];
    return [assetId, `contentHash:${contentHash}`];
}

/**
 * The run's subject refs when they say more than "these assets", else `null`.
 * Peer of Python's `subject_refs_input`: two segments of one asset share the content
 * anchor, so the refs (extent, provenance, pins) must join the identity; plain asset
 * refs add nothing and are left out so existing keys stay unchanged.
 */
export function subjectRefsInput(subjectInputs?: Record<string, unknown>[] | null): Record<string, unknown>[] | null {
    const refs = (subjectInputs ?? []).filter((r) => r !== null && typeof r === "object");
    const plain = refs.every(
        (r) => Object.keys(r).every((k) => k === "kind" || k === "assetId") && (r.kind ?? "asset") === "asset",
    );
    return plain ? null : refs;
}

/**
 * Digest of what the step was handed — its primary input and every other source.
 * Peer of Python's `declared_inputs_digest`; the golden vectors pin the two.
 */
export function declaredInputsDigest(
    inputsData: Record<string, unknown>,
    extraInputs?: Record<string, Record<string, unknown>> | null,
    subjectRefs?: Record<string, unknown>[] | null,
): string {
    const normalized = [normalizeInlineInput({ role: "primary", value: dropEphemeral(inputsData ?? {}) })];
    for (const key of Object.keys(extraInputs ?? {}).sort()) {
        normalized.push(normalizeInlineInput({ role: `input:${key}`, value: dropEphemeral((extraInputs ?? {})[key]) }));
    }
    if (subjectRefs && subjectRefs.length > 0) {
        normalized.push(normalizeInlineInput({ role: "subject", value: dropEphemeral(subjectRefs) }));
    }
    return declaredInputSetDigest(normalized);
}

export function buildStepIdentity(args: {
    ctx: Pick<NodeContext, "tenant_id" | "instance_id" | "node_id" | "version" | "config" | "secret_redactions"> &
        Partial<Pick<NodeContext, "subject_inputs">>;
    replayBlock: Record<string, unknown> | null | undefined;
    inputsData: Record<string, unknown>;
    extraInputs?: Record<string, Record<string, unknown>> | null;
    subject?: { assetId?: string; contentHash?: string | null } | null;
}): StepReplayIdentity | null {
    const { ctx, replayBlock, inputsData } = args;
    if (!replayBlock || !replayBlock.allow_reuse) return null;
    const codeDigest = String(replayBlock.code_package_digest ?? "");
    if (!codeDigest) return null;

    let assetId = String(inputsData.asset_id ?? "");
    let checksum: unknown = inputsData.asset_checksum ?? "";
    if (checksum !== null && typeof checksum === "object") {
        const c = checksum as Record<string, unknown>;
        const value = c.value ?? "";
        const algorithm = c.algorithm || "CRC64NVME";
        checksum = value ? `${algorithm}:${value}` : "";
    }
    if (!assetId || !checksum) [assetId, checksum] = subjectAnchor(args.subject);
    if (!assetId || !checksum) return null;

    const environment = process.env.ENVIRONMENT;
    if (!environment) {
        throw new Error(
            "ENVIRONMENT environment variable is required for step-replay identity (no fallback " +
                "exists). Redeploy the pipeline so the deploy worker injects it into this node Lambda.",
        );
    }

    return {
        tenantId: ctx.tenant_id,
        environment,
        assetId,
        inputChecksum: String(checksum),
        stepName: ctx.instance_id,
        nodeId: ctx.node_id,
        nodeVersion: ctx.version,
        codePackageDigest: codeDigest,
        // Over the REFERENCE form (`secret://NAME`): the digest neither encodes a
        // secret nor changes when one is rotated.
        resolvedConfigDigest: sha256Digest(
            dropEphemeral(redactSecretValues({ ...ctx.config }, ctx.secret_redactions ?? {})),
        ),
        declaredInputSetDigest: declaredInputsDigest(inputsData, args.extraInputs, subjectRefsInput(ctx.subject_inputs)),
        runtime: String(replayBlock.runtime ?? ""),
        handlerIdentity: String(replayBlock.handler_identity ?? ""),
        allowReuse: true,
    };
}

/**
 * The composite `stepReplayKey`. Must byte-match Python's
 * `compute_step_replay_key` and the backend's `compute_identity_hash`.
 */
export function computeStepReplayKey(identity: StepReplayIdentity): string {
    const stepName = identity.stepName || identity.nodeId;
    const stepDigest = sha256Digest({
        stepName,
        nodeId: identity.nodeId,
        nodeVersion: identity.nodeVersion,
        runtime: identity.runtime,
        handlerIdentity: identity.handlerIdentity,
        codePackageDigest: identity.codePackageDigest,
        replaySchemaVersion: "1",
        outputContractVersion: "1",
    });
    return sha256Digest({
        tenantId: identity.tenantId,
        environmentId: identity.environment,
        assetId: identity.assetId,
        assetChecksum: identity.inputChecksum,
        stepName,
        stepDigest,
        resolvedStepConfigDigest: identity.resolvedConfigDigest,
        declaredInputSetDigest: identity.declaredInputSetDigest,
        allowReuse: identity.allowReuse,
    });
}

function pointerKey(identity: StepReplayIdentity): { PK: string; SK: string } {
    return {
        PK: `TENANT#${identity.tenantId}#ENV#${identity.environment}#ASSET#${identity.assetId}`,
        SK: `${POINTER_SK_PREFIX}${computeStepReplayKey(identity)}`,
    };
}

/**
 * Point-read the pointer; honour it if sound. FAILS OPEN → null. A hit needs a
 * pointer that is not invalidated, status SUCCEEDED, and a manifest that still
 * loads (a dangling pointer is a miss).
 */
export async function defensiveRecheck(
    identity: StepReplayIdentity,
    loadJson: (uri: string) => Promise<unknown>,
): Promise<ReplayHit | null> {
    try {
        const table = await getTable();
        if (table === null) return null;
        const item = await table.getItem(pointerKey(identity));
        if (!item) return null;
        if (item.invalidated || item.status !== "SUCCEEDED") return null;
        const manifestUri = String(item.latestSuccessfulStepManifestUri ?? "");
        if (!manifestUri.startsWith("s3://")) return null;
        const manifest = await loadJson(manifestUri);
        if (manifest === null || typeof manifest !== "object" || Array.isArray(manifest)) return null;
        const m = manifest as Record<string, unknown>;
        const artifacts: Record<string, string> = {};
        for (const [name, entry] of Object.entries((m.artifacts as Record<string, unknown>) ?? {})) {
            const uri = entry !== null && typeof entry === "object" ? (entry as Record<string, unknown>).s3Uri : entry;
            if (uri) artifacts[name] = String(uri);
        }
        return {
            stepManifestUri: manifestUri,
            executionId: String(item.latestSuccessfulExecutionId ?? ""),
            nodeRunId: String(item.node_run_id ?? ""),
            artifacts,
            data: { ...((m.data as Record<string, unknown>) ?? {}) },
            generation: (Array.isArray(m.generation) ? m.generation : []).filter(
                (g): g is Record<string, unknown> => g !== null && typeof g === "object",
            ),
            generationTruncated: Boolean(m.generationTruncated),
        };
    } catch (err) {
        // FAILS OPEN — the step executes — but at WARNING, so a reuse lookup that
        // stopped working (table unreachable, permission missing) is visible.
        currentLogger()?.warn("Step replay lookup failed; executing instead", {
            error: err instanceof Error ? `${err.name}: ${err.message}` : String(err),
        });
        return null;
    }
}

function checksumObject(key: string): { algorithm: string; value: string } | null {
    const i = key.indexOf(":");
    if (i < 0 || i === key.length - 1) return null;
    return { algorithm: key.slice(0, i), value: key.slice(i + 1) };
}

/** Write the reference-form `step-manifest.json`; returns its URI. */
export async function writeStepManifest(args: {
    ctx: Pick<NodeContext, "execution_id" | "execution_prefix" | "data_bucket" | "instance_id" | "s3">;
    identity: StepReplayIdentity;
    artifacts: Record<string, string>;
    data: Record<string, unknown>;
    completedAt: string;
    reused?: boolean;
    reusedFromManifestUri?: string;
    reusedFromExecutionId?: string;
    status?: "SUCCEEDED" | "FAILED";
    errorUri?: string;
    generation?: ReadonlyArray<object>;
    generationTruncated?: boolean;
}): Promise<string> {
    const { ctx, identity } = args;
    const manifest: Record<string, unknown> = {
        tenantId: identity.tenantId,
        environmentId: identity.environment,
        assetId: identity.assetId,
        assetChecksum: checksumObject(identity.inputChecksum),
        executionId: ctx.execution_id,
        stepName: identity.stepName,
        nodeId: identity.nodeId,
        nodeVersion: identity.nodeVersion,
        stepReplayKey: computeStepReplayKey(identity),
        resolvedStepConfigDigest: identity.resolvedConfigDigest,
        declaredInputSetDigest: identity.declaredInputSetDigest,
        allowReuse: identity.allowReuse,
        artifacts: Object.fromEntries(
            Object.entries(args.artifacts).map(([name, uri]) => [name, { role: name, s3Uri: uri }]),
        ),
        data: args.data,
        status: args.status ?? "SUCCEEDED",
        reused: args.reused ?? false,
        completedAt: args.completedAt,
    };
    if (args.errorUri) manifest.errorUri = args.errorUri;
    if (args.generation && args.generation.length > 0) manifest.generation = [...args.generation];
    if (args.generationTruncated) manifest.generationTruncated = true;
    if (args.reused) {
        manifest.reusedFromStepManifestUri = args.reusedFromManifestUri ?? "";
        manifest.reusedFromExecutionId = args.reusedFromExecutionId ?? "";
    }
    const prefix = ctx.execution_prefix.replace(/\/+$/, "");
    const uri = `s3://${ctx.data_bucket}/${prefix}/steps/${ctx.instance_id}/step-manifest.json`;
    await ctx.s3.putJson(uri, manifest);
    return uri;
}

/**
 * Conditional pointer advance — success path ONLY, best-effort and
 * forward-only, so a stale retry never clobbers a newer result.
 */
export async function advanceReplayPointer(args: {
    identity: StepReplayIdentity;
    ctx: Pick<NodeContext, "pipeline_id" | "node_run_id" | "execution_id">;
    manifestUri: string;
    completedAt: string;
    pipelineDigest?: string;
}): Promise<boolean> {
    const { identity, ctx } = args;
    try {
        const table = await getTable();
        if (table === null) return false;
        await table.updateItem({
            Key: pointerKey(identity),
            UpdateExpression:
                "SET entityType = :et, stepReplayKey = :k, tenant_id = :t, " +
                "environment = :env, asset_id = :a, node_type = :nt, " +
                "node_version = :nv, stepName = :sn, assetChecksum = :chk, " +
                "resolvedStepConfigDigest = :cfg, declaredInputSetDigest = :in, " +
                "pipelineDigest = :pd, pipeline_id = :pid, node_run_id = :nr, " +
                "latestSuccessfulExecutionId = :e, " +
                "latestSuccessfulStepManifestUri = :u, latestCompletedAt = :c, " +
                "#s = :ok, invalidated = :f",
            ConditionExpression: "attribute_not_exists(latestCompletedAt) OR latestCompletedAt < :c",
            ExpressionAttributeNames: { "#s": "status" },
            ExpressionAttributeValues: {
                ":et": "StepReplayPointer",
                ":k": computeStepReplayKey(identity),
                ":t": identity.tenantId,
                ":env": identity.environment,
                ":a": identity.assetId,
                ":nt": identity.nodeId,
                ":nv": identity.nodeVersion,
                ":sn": identity.stepName,
                ":chk": identity.inputChecksum,
                ":cfg": identity.resolvedConfigDigest,
                ":in": identity.declaredInputSetDigest,
                ":pd": args.pipelineDigest ?? "",
                ":pid": ctx.pipeline_id,
                ":nr": ctx.node_run_id,
                ":e": ctx.execution_id,
                ":u": args.manifestUri,
                ":c": args.completedAt,
                ":ok": "SUCCEEDED",
                ":f": false,
            },
        });
        return true;
    } catch {
        // ConditionalCheckFailed (a newer pointer) or any infra error: both are
        // safe to drop — the run's own outputs are already durable.
        return false;
    }
}
