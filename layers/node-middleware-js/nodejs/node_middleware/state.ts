/**
 * `ctx.state` — the pipeline state store. Peer of Python's `medialake_node_core/state.py`
 * (spec pipeline-state-live-entities): the same scopes, operations, access checks,
 * errors and key layout, promise-based and camelCase.
 *
 * ```ts
 * const hour = await ctx.state.pipeline().get("hour");          // slot → document
 * await ctx.state.pipeline().put("hour", value, { expectedRevision: hour?.revision ?? 0 });
 * await ctx.state.step().update("carry", (v) => ({ ...v, n: (v?.n ?? 0) + 1 }));
 * await ctx.state.pipeline().increment("counts", "windows", { by: 1 });
 * const rows = await ctx.state.trigger().get({ triggerInstanceId, assetId });
 * ```
 *
 * Everything is compiled into the node's context (`context.state`): the table, the
 * tenant and pipeline ids that are the ONLY source of key values, shards, namespace,
 * scope limits, slots and access. Keys match `contracts/pipeline-state/key-vectors.json`
 * byte for byte (`state.test.mjs`). After the timeout guard ends an invocation, state
 * writes are refused with `HandlerAbandonedError`, like `ctx.s3` writes.
 */

import { createHash, randomUUID } from "node:crypto";

import type { NodeLogger } from "./node_context.ts";
import { refuseIfAbandoned } from "./run_context.ts";

// ---------------------------------------------------------------------------
// Keys — byte-identical to backend/src/pipelines/domain/state_keys.py
// ---------------------------------------------------------------------------

export const SENTINEL_GROUP = "_";
export const INLINE_THRESHOLD_BYTES = 128 * 1024;
export const MAX_UPDATE_ATTEMPTS = 20;
export const MAX_LIST_LIMIT = 100;
export const MAX_RECORDED_WRITES = 20;
const RAW_GROUP = /^[A-Za-z0-9._:-]{1,128}$/;
const DOCUMENT_NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const COUNTER_FIELD = /^[A-Za-z0-9_]{1,64}$/;
const COUNTER_PREFIX = "cnt_";
const AFTER_GROUP = "~";
const HIGH = "\x7f";
const BASE32 = "abcdefghijklmnopqrstuvwxyz234567";

function sha256(data: string | Uint8Array): Buffer {
    return createHash("sha256").update(data).digest();
}

function base32(bytes: Uint8Array): string {
    let bits = 0;
    let value = 0;
    let out = "";
    for (const byte of bytes) {
        value = (value << 8) | byte;
        bits += 8;
        while (bits >= 5) {
            out += BASE32[(value >>> (bits - 5)) & 31];
            bits -= 5;
        }
    }
    if (bits > 0) out += BASE32[(value << (5 - bits)) & 31];
    return out;
}

/** The encoded group `gk`: raw when safe, else `~` + 26 lower-case base32 chars of SHA-256. */
export function encodeGroup(raw: string): string {
    if (raw === "") return SENTINEL_GROUP;
    if (raw !== SENTINEL_GROUP && RAW_GROUP.test(raw)) return raw;
    return "~" + base32(sha256(raw)).slice(0, 26);
}

/** First byte of SHA-256(`value`) mod `partitions`. */
export function shardFor(value: string, partitions: number): number {
    return sha256(value)[0] % partitions;
}

function statePk(tenantId: string, pipelineId: string, shard: number): string {
    return `TENANT#${tenantId}#PIPE#${pipelineId}#STATE#${shard}`;
}

function triggerPk(tenantId: string, pipelineId: string): string {
    return `TENANT#${tenantId}#PIPE#${pipelineId}#TRIG`;
}

type Scope = "pipeline" | "step" | "execution";

function docPrefix(scope: Scope, ns: string, gk: string, instanceId: string, executionId: string): string {
    if (scope === "pipeline") return `PS#${ns}#G#${gk}#N#`;
    if (scope === "step") return `SS#${ns}#I#${instanceId}#G#${gk}#N#`;
    return `XS#${executionId}#N#`;
}

export function stateKey(args: {
    tenantId: string;
    pipelineId: string;
    partitions: number;
    scope: Scope;
    ns: string;
    gk?: string;
    instanceId?: string;
    executionId?: string;
    name: string;
}): { PK: string; SK: string } {
    const gk = args.gk || SENTINEL_GROUP;
    const shard = shardFor(args.scope === "execution" ? (args.executionId ?? "") : gk, args.partitions);
    return {
        PK: statePk(args.tenantId, args.pipelineId, shard),
        SK: docPrefix(args.scope, args.ns, gk, args.instanceId ?? "", args.executionId ?? "") + args.name,
    };
}

export function overflowKey(
    tenantId: string,
    pipelineId: string,
    scope: string,
    sk: string,
    revision: number,
    nonce: string,
): string {
    const h = sha256(sk).toString("hex").slice(0, 32);
    return `pipeline-state/${tenantId}/${pipelineId}/${scope}/${h}/${Math.trunc(revision)}-${nonce}.json`;
}

// ---------------------------------------------------------------------------
// Errors (aliases in contracts/errors/error-classes.json)
// ---------------------------------------------------------------------------

class StateError extends Error {
    constructor(name: string, message: string) {
        super(message);
        this.name = name;
    }
}

export class StateRevisionConflict extends StateError {
    readonly expected: number;
    readonly found: number | null;
    constructor(scope: string, name: string, expected: number, found: number | null) {
        super("StateRevisionConflict", `${scope} state document '${name}': expected revision ${expected}, found ${found}`);
        this.expected = expected;
        this.found = found;
    }
}
export class StateConflictExhausted extends StateError {
    constructor(message: string) {
        super("StateConflictExhausted", message);
    }
}
export class StateAccessDenied extends StateError {
    constructor(message: string) {
        super("StateAccessDenied", message);
    }
}
export class StateGroupRequired extends StateError {
    constructor(message: string) {
        super("StateGroupRequired", message);
    }
}
export class StateNotEnabled extends StateError {
    constructor(message: string) {
        super("StateNotEnabled", message);
    }
}
export class StateTooLarge extends StateError {
    constructor(message: string) {
        super("StateTooLarge", message);
    }
}
export class StateKindMismatch extends StateError {
    constructor(message: string) {
        super("StateKindMismatch", message);
    }
}
export class StateUnavailable extends StateError {
    constructor(message: string) {
        super("StateUnavailable", message);
    }
}

/** Returned by an `update` function: leave the document as it is. */
export const NO_CHANGE: unique symbol = Symbol("NO_CHANGE");
/** Returned by an `update` function: delete the document. */
export const DELETE: unique symbol = Symbol("DELETE");

export interface StateDocument {
    name: string;
    value: Record<string, unknown>;
    revision: number;
    updatedAt: string;
    sizeBytes: number;
    writer: Record<string, unknown>;
    kind: "doc" | "counter";
    expiresAt: number;
}

export interface StateWrite {
    scope: Scope;
    name: string;
    group: string;
    revision: number;
    size_bytes: number;
    overflow: boolean;
}

// ---------------------------------------------------------------------------
// Storage seam — the SDK adapter below, or an in-memory fake in tests
// ---------------------------------------------------------------------------

export type Item = Record<string, unknown>;

/** A failed write condition; `found` is the current row when there is one. */
export class ConditionFailed extends Error {
    readonly found: Item | undefined;
    constructor(found: Item | undefined) {
        super("conditional check failed");
        this.name = "ConditionalCheckFailedException";
        this.found = found;
    }
}

/** The write condition: the row must not exist, or must be at `revision` (and a doc). */
export interface WriteCondition {
    mustNotExist: boolean;
    revision?: number;
    docOnly?: boolean;
}

export interface StateTable {
    get(key: { PK: string; SK: string }): Promise<Item | undefined>;
    /** Put `item`; returns the replaced row. Throws `ConditionFailed`. */
    put(item: Item, condition: WriteCondition): Promise<Item | undefined>;
    /** Delete; returns the deleted row. Throws `ConditionFailed`. */
    remove(key: { PK: string; SK: string }, condition: WriteCondition): Promise<Item | undefined>;
    /** ADD `by` to a counter field and set `attributes`; returns the new row. Throws `ConditionFailed` on a doc row. */
    addCounter(key: { PK: string; SK: string }, field: string, by: number, attributes: Item): Promise<Item>;
    query(params: {
        pk: string;
        beginsWith?: string;
        between?: [string, string];
        limit?: number;
        startKey?: Item;
    }): Promise<{ items: Item[]; lastKey?: Item }>;
}

export interface StateObjects {
    get(bucket: string, key: string): Promise<Uint8Array>;
    put(bucket: string, key: string, body: Uint8Array, checksumSha256: string): Promise<void>;
    remove(bucket: string, key: string): Promise<void>;
}

let tableOverride: StateTable | undefined;
let objectsOverride: StateObjects | undefined;

/** Inject a table / object store (tests); `undefined` restores the SDK-backed ones. */
export function setStateTable(table: StateTable | undefined): void {
    tableOverride = table;
}
export function setStateObjects(objects: StateObjects | undefined): void {
    objectsOverride = objects;
}

function awsCode(err: unknown): string {
    const e = err as { name?: unknown; Code?: unknown; code?: unknown; $metadata?: { httpStatusCode?: number } } | null;
    for (const c of [e?.name, e?.Code, e?.code]) if (typeof c === "string" && c) return c;
    const status = e?.$metadata?.httpStatusCode;
    return typeof status === "number" ? String(status) : "";
}

/**
 * The row a failed condition returned, decoded from the wire format.
 *
 * Decoded here rather than with `@aws-sdk/util-dynamodb`'s `unmarshall`: every Node
 * node bundles this layer against its own node_modules, and a layer import the node
 * does not declare fails its esbuild build. Numbers decode to `number` (only the
 * revision is read from a conflict row).
 */
function decodeWireValue(v: unknown): unknown {
    if (!v || typeof v !== "object" || Array.isArray(v)) return v;
    const [type, inner] = Object.entries(v as Record<string, unknown>)[0] ?? [];
    switch (type) {
        case "S":
        case "B":
        case "BOOL":
            return inner;
        case "NULL":
            return null;
        case "N":
            return Number(inner);
        case "SS":
        case "BS":
            return new Set(inner as unknown[]);
        case "NS":
            return new Set((inner as string[]).map(Number));
        case "L":
            return (inner as unknown[]).map(decodeWireValue);
        case "M":
            return decodeWireItem(inner as Record<string, unknown>);
        default:
            return v;
    }
}

function decodeWireItem(raw: Record<string, unknown>): Item {
    const out: Item = {};
    for (const [k, v] of Object.entries(raw)) out[k] = decodeWireValue(v);
    return out;
}

async function sdkTable(tableName: string): Promise<StateTable> {
    const { DynamoDBClient } = await import("@aws-sdk/client-dynamodb");
    const lib = await import("@aws-sdk/lib-dynamodb");
    const doc = lib.DynamoDBDocumentClient.from(new DynamoDBClient({}), {
        marshallOptions: { removeUndefinedValues: true },
    });
    const condition = (c: WriteCondition): { ConditionExpression: string; values: Item } => {
        if (c.mustNotExist) return { ConditionExpression: "attribute_not_exists(PK)", values: {} };
        if (c.docOnly) {
            return {
                ConditionExpression: "revision = :expected AND (attribute_not_exists(kind) OR kind = :doc)",
                values: { ":expected": c.revision, ":doc": "doc" },
            };
        }
        return { ConditionExpression: "revision = :expected", values: { ":expected": c.revision } };
    };
    const failed = (err: unknown): never => {
        if (awsCode(err) === "ConditionalCheckFailedException") {
            const raw = (err as { Item?: Record<string, unknown> }).Item;
            throw new ConditionFailed(raw ? decodeWireItem(raw) : undefined);
        }
        throw err;
    };
    return {
        async get(key) {
            const resp = await doc.send(new lib.GetCommand({ TableName: tableName, Key: key, ConsistentRead: true }));
            return resp.Item as Item | undefined;
        },
        async put(item, c) {
            const { ConditionExpression, values } = condition(c);
            try {
                const resp = await doc.send(
                    new lib.PutCommand({
                        TableName: tableName,
                        Item: item,
                        ConditionExpression,
                        ...(Object.keys(values).length ? { ExpressionAttributeValues: values } : {}),
                        ReturnValues: "ALL_OLD",
                        ReturnValuesOnConditionCheckFailure: "ALL_OLD",
                    }),
                );
                return resp.Attributes as Item | undefined;
            } catch (err) {
                return failed(err);
            }
        },
        async remove(key, c) {
            const { ConditionExpression, values } = condition({ ...c, docOnly: false });
            try {
                const resp = await doc.send(
                    new lib.DeleteCommand({
                        TableName: tableName,
                        Key: key,
                        ConditionExpression,
                        ...(Object.keys(values).length ? { ExpressionAttributeValues: values } : {}),
                        ReturnValues: "ALL_OLD",
                        ReturnValuesOnConditionCheckFailure: "ALL_OLD",
                    }),
                );
                return resp.Attributes as Item | undefined;
            } catch (err) {
                return failed(err);
            }
        },
        async addCounter(key, field, by, attributes) {
            const names: Record<string, string> = {
                "#kind": "kind",
                "#created": "created_at",
                "#f": COUNTER_PREFIX + field,
                "#rev": "revision",
            };
            const values: Item = { ":counter": "counter", ":by": by, ":one": 1, ":now": attributes.updated_at };
            const sets = ["#kind = :counter", "#created = if_not_exists(#created, :now)"];
            Object.entries(attributes).forEach(([k, v], i) => {
                names[`#a${i}`] = k;
                values[`:a${i}`] = v;
                sets.push(`#a${i} = :a${i}`);
            });
            try {
                const resp = await doc.send(
                    new lib.UpdateCommand({
                        TableName: tableName,
                        Key: key,
                        UpdateExpression: `SET ${sets.join(", ")} ADD #f :by, #rev :one`,
                        ConditionExpression: "attribute_not_exists(#kind) OR #kind = :counter",
                        ExpressionAttributeNames: names,
                        ExpressionAttributeValues: values,
                        ReturnValues: "ALL_NEW",
                    }),
                );
                return (resp.Attributes ?? {}) as Item;
            } catch (err) {
                return failed(err);
            }
        },
        async query(params) {
            const values: Item = { ":pk": params.pk };
            let expr = "PK = :pk";
            if (params.beginsWith !== undefined) {
                expr += " AND begins_with(SK, :p)";
                values[":p"] = params.beginsWith;
            } else if (params.between) {
                expr += " AND SK BETWEEN :lo AND :hi";
                values[":lo"] = params.between[0];
                values[":hi"] = params.between[1];
            }
            const resp = await doc.send(
                new lib.QueryCommand({
                    TableName: tableName,
                    KeyConditionExpression: expr,
                    ExpressionAttributeValues: values,
                    ConsistentRead: true,
                    ...(params.limit ? { Limit: params.limit } : {}),
                    ...(params.startKey ? { ExclusiveStartKey: params.startKey } : {}),
                }),
            );
            return { items: (resp.Items ?? []) as Item[], lastKey: resp.LastEvaluatedKey as Item | undefined };
        },
    };
}

async function sdkObjects(): Promise<StateObjects> {
    const s3 = await import("@aws-sdk/client-s3");
    const client = new s3.S3Client({});
    return {
        async get(bucket, key) {
            const resp = await client.send(new s3.GetObjectCommand({ Bucket: bucket, Key: key }));
            return resp.Body.transformToByteArray();
        },
        async put(bucket, key, body, checksumSha256) {
            await client.send(
                new s3.PutObjectCommand({
                    Bucket: bucket,
                    Key: key,
                    Body: body,
                    ContentType: "application/json",
                    ChecksumSHA256: checksumSha256,
                }),
            );
        },
        async remove(bucket, key) {
            await client.send(new s3.DeleteObjectCommand({ Bucket: bucket, Key: key }));
        },
    };
}

const THROTTLE_CODES = new Set([
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "RequestLimitExceeded",
    "InternalServerError",
    "ServiceUnavailable",
    "SlowDown",
    "InternalError",
]);
/**
 * The DynamoDB answers that mean the partition or the table refused the request rate
 * (`PipelineStateThrottled`): a hot partition, an on-demand table's maximum throughput,
 * and the account limit. Same set as the Python peer (Phase 4).
 */
const THROTTLED_METRIC_CODES = new Set([
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "RequestLimitExceeded",
]);
const ACCESS_DENIED_CODES = new Set(["AccessDenied", "AccessDeniedException"]);

/** A NodePermanentError-shaped error (the classifier matches on the name). */
function permanent(message: string): Error {
    const err = new Error(message);
    err.name = "NodePermanentError";
    return err;
}

function encodeCursor(value: Item | undefined): string | null {
    if (!value) return null;
    return Buffer.from(JSON.stringify(sortKeys(value))).toString("base64url");
}

function decodeCursor(cursor: string | null | undefined): Item | null {
    if (!cursor) return null;
    try {
        const parsed = JSON.parse(Buffer.from(cursor, "base64url").toString("utf-8"));
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Item;
    } catch {
        /* fall through */
    }
    throw new StateAccessDenied("state cursor does not decode");
}

function sortKeys(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(sortKeys);
    if (value && typeof value === "object") {
        return Object.fromEntries(
            Object.keys(value as Item)
                .sort()
                .map((k) => [k, sortKeys((value as Item)[k])]),
        );
    }
    return value;
}

/** Canonical JSON of a document: sorted keys, no whitespace (Python's `sort_keys`). */
function canonical(value: Record<string, unknown>): string {
    return JSON.stringify(sortKeys(value));
}

// ---------------------------------------------------------------------------
// The store
// ---------------------------------------------------------------------------

export interface StateBlock {
    table: string;
    tenant_id: string;
    pipeline_id: string;
    partitions: number;
    grouped: boolean;
    ns: string;
    scopes: Record<string, { ttl_days: number; max_bytes: number }>;
    slots?: Record<string, { name: string; access: string; sensitive?: boolean }>;
    step?: { access: string; schema_version?: number; sensitive?: boolean };
    execution?: { access: string };
    trigger?: { access: string };
    overflow_bucket?: string;
    overflow_prefix?: string;
}

export interface StateStoreOptions {
    runGroup?: string;
    ctxTenantId: string;
    executionId: string;
    instanceId: string;
    nodeId: string;
    version: string;
    nodeRunId: string;
    subjectAssetIds?: string[];
    triggerInstanceIds?: string[];
    logger?: NodeLogger;
}

/** `ctx.state`. Clients are created lazily on the first call that needs one. */
export class StateStore {
    readonly block: StateBlock | null;
    readonly runGroup: string;
    readonly opts: StateStoreOptions;
    readonly writer: Record<string, string>;
    readonly nonce: string;
    /** Writes this run made, reported on NodeRunCompleted (`state_writes`). */
    readonly writes: StateWrite[] = [];
    writesTruncated = false;
    /** Counters for the run's EMF metrics (`PipelineState*`). */
    readonly counters: Record<string, number> = {};
    /** `SK -> revision` of rows a read reported absent (expired, other schema version). */
    readonly hidden = new Map<string, number>();
    private tablePromise: Promise<StateTable> | null = null;
    private objectsPromise: Promise<StateObjects> | null = null;

    constructor(block: unknown, opts: StateStoreOptions) {
        this.block =
            block && typeof block === "object" && !Array.isArray(block) && Object.keys(block).length
                ? (block as StateBlock)
                : null;
        this.runGroup = String(opts.runGroup ?? "");
        this.opts = opts;
        this.writer = {
            node_id: opts.nodeId,
            version: opts.version,
            instance_id: opts.instanceId,
            execution_id: opts.executionId,
            node_run_id: opts.nodeRunId,
        };
        this.nonce = opts.nodeRunId || randomUUID().replace(/-/g, "");
    }

    get enabled(): boolean {
        return this.block !== null;
    }

    pipeline(opts: { group?: string } = {}): StateScope {
        this.check("pipeline");
        return new StateScope(this, "pipeline", this.group(opts.group));
    }

    step(opts: { group?: string } = {}): StateScope {
        this.check("step");
        return new StateScope(this, "step", this.group(opts.group));
    }

    execution(): StateScope {
        this.check("execution");
        return new StateScope(this, "execution", "");
    }

    trigger(): TriggerStateReader {
        const block = this.requireBlock();
        if (!block.trigger) throw new StateAccessDenied("this node does not declare state.trigger");
        return new TriggerStateReader(this);
    }

    async pipelineGroups(
        opts: { limit?: number; cursor?: string | null } = {},
    ): Promise<{ groups: Array<{ gk: string; group: string; documents: number }>; cursor: string | null }> {
        this.check("pipeline");
        return this.listGroups(`PS#${this.block!.ns}#G#`, opts.limit ?? 100, opts.cursor ?? null);
    }

    // -- checks --

    requireBlock(): StateBlock {
        if (this.block === null) {
            throw new StateNotEnabled(
                "pipeline state is not enabled: the pipeline has no settings.state, or this " +
                    "node's manifest declares no state block",
            );
        }
        if (this.opts.ctxTenantId && this.opts.ctxTenantId !== this.block.tenant_id) {
            throw new StateAccessDenied(
                "the run's tenant differs from the pipeline's compiled tenant; state is " +
                    "refused rather than keyed under another tenant",
            );
        }
        return this.block;
    }

    private check(scope: Scope): void {
        const block = this.requireBlock();
        if (scope === "pipeline") {
            if (!block.slots || Object.keys(block.slots).length === 0) {
                throw new StateAccessDenied("this node declares no state.pipeline slots");
            }
        } else if (!block[scope]) {
            throw new StateAccessDenied(`this node does not declare state.${scope}`);
        }
        if (!(scope in (block.scopes ?? {}))) {
            throw new StateAccessDenied(`settings.state.scopes does not enable the ${scope} scope`);
        }
    }

    private group(group: string | undefined): string {
        if (group !== undefined) {
            if (typeof group !== "string" || group === "") {
                throw new StateAccessDenied("an explicit state group must be a non-empty string");
            }
            return group;
        }
        if (this.runGroup) return this.runGroup;
        if (this.block?.grouped) {
            throw new StateGroupRequired(
                "this run has no state group (its start origin is groupless); pass { group } " +
                    "to address a group explicitly",
            );
        }
        return "";
    }

    // -- clients --

    table(): Promise<StateTable> {
        if (tableOverride) return Promise.resolve(tableOverride);
        this.tablePromise ??= sdkTable(this.block!.table);
        return this.tablePromise;
    }

    objects(): Promise<StateObjects> {
        if (objectsOverride) return Promise.resolve(objectsOverride);
        this.objectsPromise ??= sdkObjects();
        return this.objectsPromise;
    }

    /** One AWS call, with its failures mapped onto the state errors. */
    async call<T>(fn: () => Promise<T>): Promise<T> {
        try {
            return await fn();
        } catch (err) {
            if (err instanceof ConditionFailed) throw err;
            const code = awsCode(err);
            if (THROTTLE_CODES.has(code) || code.startsWith("5")) {
                if (THROTTLED_METRIC_CODES.has(code)) this.count("PipelineStateThrottled");
                throw new StateUnavailable(`state store unavailable: ${code}`);
            }
            if (ACCESS_DENIED_CODES.has(code)) {
                throw permanent(`the pipeline role lacks a pipeline-state grant (${code}); redeploy the pipeline`);
            }
            throw err;
        }
    }

    count(metric: string, value = 1): void {
        this.counters[metric] = (this.counters[metric] ?? 0) + value;
    }

    log(level: "info" | "warn" | "error", message: string, extra: Record<string, unknown>): void {
        this.opts.logger?.[level]?.(message, extra);
    }

    recordWrite(entry: StateWrite): void {
        if (this.writes.length >= MAX_RECORDED_WRITES) {
            this.writesTruncated = true;
            return;
        }
        this.writes.push(entry);
    }

    private async listGroups(
        prefix: string,
        limit: number,
        cursor: string | null,
    ): Promise<{ groups: Array<{ gk: string; group: string; documents: number }>; cursor: string | null }> {
        const block = this.block!;
        const pageLimit = Math.max(1, Math.min(MAX_LIST_LIMIT, Math.trunc(limit)));
        const position = decodeCursor(cursor) ?? {};
        let shard = Number(position.shard ?? 0);
        let after = String(position.after_gk ?? "");
        if (!Number.isInteger(shard) || shard < 0 || shard >= block.partitions || after.includes("#")) {
            throw new StateAccessDenied("state cursor names rows outside this scope");
        }
        const now = Math.floor(Date.now() / 1000);
        const groups: Array<{ gk: string; group: string; documents: number }> = [];
        const table = await this.table();
        while (shard < block.partitions) {
            const low = after ? `${prefix}${after}#${AFTER_GROUP}` : prefix;
            let startKey: Item | undefined;
            do {
                const page = await this.call(() =>
                    table.query({
                        pk: statePk(block.tenant_id, block.pipeline_id, shard),
                        between: [low, `${prefix}${HIGH}`],
                        startKey,
                    }),
                );
                this.count("PipelineStateRead");
                for (const item of page.items) {
                    if (item.ttl !== undefined && Number(item.ttl) <= now) continue;
                    const gk = String(item.gk ?? String(item.SK).slice(prefix.length).split("#")[0]);
                    const last = groups[groups.length - 1];
                    if (last && last.gk === gk) {
                        last.documents += 1;
                        continue;
                    }
                    if (groups.length === pageLimit) {
                        return { groups, cursor: encodeCursor({ shard, after_gk: last.gk }) };
                    }
                    groups.push({ gk, group: String(item.group ?? gk), documents: 1 });
                }
                startKey = page.lastKey;
            } while (startKey);
            shard += 1;
            after = "";
            if (groups.length === pageLimit) {
                return {
                    groups,
                    cursor: shard < block.partitions ? encodeCursor({ shard, after_gk: "" }) : null,
                };
            }
        }
        return { groups, cursor: null };
    }
}

type UpdateFn = (value: Record<string, unknown> | null) => Record<string, unknown> | typeof NO_CHANGE | typeof DELETE;

/** One scope (and group): get / put / delete / update / increment / list. */
export class StateScope {
    private readonly store: StateStore;
    private readonly scope: Scope;
    private readonly group: string;
    private readonly block: StateBlock;
    private readonly gk: string;
    private readonly limits: { ttl_days?: number; max_bytes?: number };

    constructor(store: StateStore, scope: Scope, group: string) {
        this.store = store;
        this.scope = scope;
        this.group = group;
        this.block = store.block!;
        this.gk = scope === "execution" ? "" : encodeGroup(group);
        this.limits = this.block.scopes?.[scope] ?? {};
    }

    private documentName(name: string, write: boolean): { document: string; sensitive: boolean } {
        if (this.scope === "pipeline") {
            const slot = this.block.slots?.[name];
            if (!slot) throw new StateAccessDenied(`this node declares no state.pipeline slot '${name}'`);
            if (write && slot.access !== "read_write") {
                throw new StateAccessDenied(`state.pipeline slot '${name}' is read-only for this node`);
            }
            return { document: String(slot.name || name), sensitive: Boolean(slot.sensitive) };
        }
        const declared = (this.block[this.scope] ?? {}) as { access?: string; sensitive?: boolean };
        if (write && declared.access !== "read_write") {
            throw new StateAccessDenied(`the ${this.scope} state scope is read-only for this node`);
        }
        if (typeof name !== "string" || !DOCUMENT_NAME.test(name)) {
            throw new StateAccessDenied(`'${name}' is not a document name (1-64 of a-z, 0-9, '_' and '-')`);
        }
        return { document: name, sensitive: Boolean(declared.sensitive) };
    }

    private key(document: string): { PK: string; SK: string } {
        return stateKey({
            tenantId: this.block.tenant_id,
            pipelineId: this.block.pipeline_id,
            partitions: this.block.partitions,
            scope: this.scope,
            ns: this.block.ns,
            gk: this.gk || SENTINEL_GROUP,
            instanceId: this.store.opts.instanceId,
            executionId: this.store.opts.executionId,
            name: document,
        });
    }

    private prefix(): string {
        return docPrefix(this.scope, this.block.ns, this.gk, this.store.opts.instanceId, this.store.opts.executionId);
    }

    private schemaVersion(): number {
        return Number(this.block.step?.schema_version ?? 1);
    }

    // -- reads --

    async get(name: string): Promise<StateDocument | null> {
        const { document } = this.documentName(name, false);
        return this.read(document, true);
    }

    private async read(document: string, retryOverflow: boolean): Promise<StateDocument | null> {
        const key = this.key(document);
        const table = await this.store.table();
        const item = await this.store.call(() => table.get(key));
        this.store.count("PipelineStateRead");
        if (!item) {
            this.store.hidden.delete(key.SK);
            return null;
        }
        const revision = Number(item.revision ?? 0);
        if (item.ttl !== undefined && Number(item.ttl) <= Math.floor(Date.now() / 1000)) {
            this.store.hidden.set(key.SK, revision); // TTL deletion lags; expired reads as absent
            return null;
        }
        if (this.scope === "step" && Number(item.schema_version ?? 1) !== this.schemaVersion()) {
            this.store.hidden.set(key.SK, revision);
            this.store.log("warn", "StateSchemaReset: a step document of another schema version reads as absent", {
                name: document,
                found: Number(item.schema_version ?? 1),
                expected: this.schemaVersion(),
            });
            return null;
        }
        this.store.hidden.delete(key.SK);
        const kind = item.kind === "counter" ? "counter" : "doc";
        let value: Record<string, unknown>;
        if (kind === "counter") {
            value = Object.fromEntries(
                Object.entries(item)
                    .filter(([k]) => k.startsWith(COUNTER_PREFIX))
                    .map(([k, v]) => [k.slice(COUNTER_PREFIX.length), Number(v)]),
            );
        } else if (item.overflow_uri) {
            const body = await this.readOverflow(document, item, retryOverflow);
            if (body === null) return this.read(document, false);
            value = body;
        } else {
            value = JSON.parse(String(item.doc ?? "{}")) as Record<string, unknown>;
        }
        return {
            name: document,
            value,
            revision,
            updatedAt: String(item.updated_at ?? ""),
            sizeBytes: Number(item.doc_bytes ?? 0),
            writer: (item.writer ?? {}) as Record<string, unknown>,
            kind,
            expiresAt: Number(item.ttl ?? 0),
        };
    }

    /** The overflow body; `null` asks the caller to re-read the row once. */
    private async readOverflow(document: string, item: Item, retry: boolean): Promise<Record<string, unknown> | null> {
        const uri = String(item.overflow_uri);
        const rest = uri.slice("s3://".length);
        const slash = rest.indexOf("/");
        const bucket = rest.slice(0, slash);
        const key = rest.slice(slash + 1);
        const objects = await this.store.objects();
        let body: Uint8Array;
        try {
            body = await objects.get(bucket, key);
        } catch (err) {
            const code = awsCode(err);
            if (code === "NoSuchKey" || code === "404" || ACCESS_DENIED_CODES.has(code) || code === "403") {
                if (retry) return null; // a newer revision replaced the body between our reads
                if (ACCESS_DENIED_CODES.has(code) || code === "403") {
                    throw permanent("the pipeline role cannot read its state overflow prefix; redeploy");
                }
                throw new StateUnavailable(`state overflow body for '${document}' is missing`);
            }
            if (code.startsWith("5") || THROTTLE_CODES.has(code)) {
                throw new StateUnavailable(`state overflow read failed: ${code}`);
            }
            throw err;
        }
        if (sha256(body).toString("hex") !== String(item.doc_sha256 ?? "")) {
            this.store.log("error", "State overflow body fails its checksum", { name: document });
            throw new StateUnavailable(`state overflow body for '${document}' fails its checksum`);
        }
        const parsed = JSON.parse(Buffer.from(body).toString("utf-8"));
        return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    }

    async list(
        opts: { prefix?: string; limit?: number; cursor?: string | null } = {},
    ): Promise<{ entries: Array<Record<string, unknown>>; cursor: string | null }> {
        const base = this.prefix();
        const pk = this.key("x").PK;
        const start = decodeCursor(opts.cursor ?? null);
        if (start && (start.PK !== pk || !String(start.SK ?? "").startsWith(base))) {
            throw new StateAccessDenied("state cursor names rows outside this scope");
        }
        const table = await this.store.table();
        const page = await this.store.call(() =>
            table.query({
                pk,
                beginsWith: base + (opts.prefix ?? ""),
                limit: Math.max(1, Math.min(MAX_LIST_LIMIT, Math.trunc(opts.limit ?? 100))),
                startKey: start ?? undefined,
            }),
        );
        this.store.count("PipelineStateRead");
        const now = Math.floor(Date.now() / 1000);
        const entries = page.items
            .filter((i) => i.ttl === undefined || Number(i.ttl) > now)
            .map((i) => ({
                name: String(i.SK).slice(base.length),
                revision: Number(i.revision ?? 0),
                size_bytes: Number(i.doc_bytes ?? 0),
                updated_at: String(i.updated_at ?? ""),
                kind: String(i.kind ?? "doc"),
            }));
        return { entries, cursor: encodeCursor(page.lastKey) };
    }

    // -- writes --

    private baseItem(document: string, key: { PK: string; SK: string }, sensitive: boolean): Item {
        const now = new Date().toISOString();
        const item: Item = {
            ...key,
            type: "PIPELINE_STATE",
            tenant_id: this.block.tenant_id,
            pipeline_id: this.block.pipeline_id,
            scope: this.scope,
            ns: this.block.ns,
            shard: Number(key.PK.slice(key.PK.lastIndexOf("#") + 1)),
            name: document,
            sensitive,
            writer: { ...this.store.writer },
            updated_at: now,
            ttl: Math.floor(Date.now() / 1000) + Number(this.limits.ttl_days ?? 1) * 86_400,
        };
        if (this.scope !== "execution") {
            item.group = this.group;
            item.gk = this.gk;
        }
        if (this.scope === "step") {
            item.instance_id = this.store.opts.instanceId;
            item.schema_version = this.schemaVersion();
        }
        if (this.scope === "execution") item.execution_id = this.store.opts.executionId;
        return item;
    }

    private condition(sk: string, expected: number, docOnly: boolean): WriteCondition {
        const hidden = this.store.hidden.get(sk);
        if (expected === 0 && hidden === undefined) return { mustNotExist: true };
        return { mustNotExist: false, revision: expected === 0 ? hidden : expected, docOnly };
    }

    async put(name: string, value: Record<string, unknown>, opts: { expectedRevision: number }): Promise<StateDocument> {
        refuseIfAbandoned("a state write");
        const { document, sensitive } = this.documentName(name, true);
        if (!value || typeof value !== "object" || Array.isArray(value)) {
            throw new TypeError("a state document value must be a JSON object");
        }
        const text = canonical(value);
        const body = Buffer.from(text, "utf-8");
        const limit = Number(this.limits.max_bytes ?? 0);
        if (limit && body.length > limit) {
            this.store.log("error", "State document too large", { name: document, size: body.length, limit });
            throw new StateTooLarge(`'${document}' is ${body.length} bytes; the scope allows ${limit}`);
        }
        const expected = Math.trunc(opts.expectedRevision);
        const key = this.key(document);
        // Writing over a hidden row (expired, or a step row of another schema version)
        // continues its revision, so a reader that saw the old row never sees a reused one.
        const revision = (expected === 0 ? (this.store.hidden.get(key.SK) ?? 0) : expected) + 1;
        const item = this.baseItem(document, key, sensitive);
        Object.assign(item, {
            kind: "doc",
            revision,
            doc_bytes: body.length,
            doc_sha256: sha256(body).toString("hex"),
            created_at: item.updated_at,
        });
        let overflowUri = "";
        if (body.length > INLINE_THRESHOLD_BYTES) {
            const bucket = String(this.block.overflow_bucket ?? "");
            const objectKey = overflowKey(
                this.block.tenant_id,
                this.block.pipeline_id,
                this.scope,
                key.SK,
                revision,
                this.store.nonce,
            );
            const objects = await this.store.objects();
            await this.store.call(() => objects.put(bucket, objectKey, body, sha256(body).toString("base64")));
            overflowUri = `s3://${bucket}/${objectKey}`;
            item.overflow_uri = overflowUri;
            this.store.count("PipelineStateOverflowWrite");
        } else {
            item.doc = text;
        }
        const table = await this.store.table();
        let old: Item | undefined;
        try {
            old = await this.store.call(() => table.put(item, this.condition(key.SK, expected, true)));
        } catch (err) {
            // The loser of a race deletes its own body, so it never overwrites the winner's.
            if (overflowUri) await this.deleteObject(overflowUri);
            if (!(err instanceof ConditionFailed)) throw err;
            if (err.found?.kind === "counter") throw new StateKindMismatch(`'${document}' is a counter document`);
            const found = err.found?.revision !== undefined ? Number(err.found.revision) : null;
            this.store.count("PipelineStateRevisionConflict");
            this.store.log("info", "State revision conflict", { scope: this.scope, name: document, expected, found });
            throw new StateRevisionConflict(this.scope, document, expected, found);
        }
        this.store.hidden.delete(key.SK);
        const previous = String(old?.overflow_uri ?? "");
        if (previous && previous !== overflowUri) await this.deleteObject(previous);
        this.store.count("PipelineStateWrite");
        this.store.count("PipelineStateBytesWritten", body.length);
        this.store.recordWrite({
            scope: this.scope,
            name: document,
            group: this.group,
            revision,
            size_bytes: body.length,
            overflow: Boolean(overflowUri),
        });
        return {
            name: document,
            value,
            revision,
            updatedAt: String(item.updated_at),
            sizeBytes: body.length,
            writer: { ...this.store.writer },
            kind: "doc",
            expiresAt: Number(item.ttl),
        };
    }

    private async deleteObject(uri: string): Promise<void> {
        const rest = uri.slice("s3://".length);
        const slash = rest.indexOf("/");
        try {
            const objects = await this.store.objects();
            await objects.remove(rest.slice(0, slash), rest.slice(slash + 1));
        } catch {
            this.store.log("warn", "Could not delete a state overflow body", { uri });
        }
    }

    async delete(name: string, opts: { expectedRevision: number }): Promise<void> {
        refuseIfAbandoned("a state write");
        const { document } = this.documentName(name, true);
        const key = this.key(document);
        const expected = Math.trunc(opts.expectedRevision);
        const table = await this.store.table();
        let old: Item | undefined;
        try {
            old = await this.store.call(() => table.remove(key, this.condition(key.SK, expected, false)));
        } catch (err) {
            if (!(err instanceof ConditionFailed)) throw err;
            const found = err.found?.revision !== undefined ? Number(err.found.revision) : null;
            this.store.count("PipelineStateRevisionConflict");
            throw new StateRevisionConflict(this.scope, document, expected, found);
        }
        this.store.hidden.delete(key.SK);
        if (old?.overflow_uri) await this.deleteObject(String(old.overflow_uri));
        this.store.count("PipelineStateWrite");
        this.store.recordWrite({ scope: this.scope, name: document, group: this.group, revision: 0, size_bytes: 0, overflow: false });
    }

    async update(name: string, fn: UpdateFn, opts: { maxAttempts?: number } = {}): Promise<StateDocument | null> {
        const attempts = Math.max(1, Math.min(MAX_UPDATE_ATTEMPTS, Math.trunc(opts.maxAttempts ?? 5)));
        for (let i = 0; i < attempts; i += 1) {
            const current = await this.get(name);
            const outcome = fn(current === null ? null : current.value);
            if (outcome === NO_CHANGE) return current;
            try {
                if (outcome === DELETE) {
                    if (current !== null) await this.delete(name, { expectedRevision: current.revision });
                    return null;
                }
                return await this.put(name, outcome, { expectedRevision: current === null ? 0 : current.revision });
            } catch (err) {
                if (err instanceof StateRevisionConflict) continue;
                throw err;
            }
        }
        this.store.count("PipelineStateConflictExhausted");
        this.store.log("warn", "State update ran out of attempts", { name, attempts });
        throw new StateConflictExhausted(`state document '${name}' kept changing under ${attempts} attempts`);
    }

    async increment(name: string, field: string, opts: { by?: number } = {}): Promise<number> {
        refuseIfAbandoned("a state write");
        const { document, sensitive } = this.documentName(name, true);
        if (!COUNTER_FIELD.test(String(field))) throw new StateAccessDenied(`'${field}' is not a counter field name`);
        const by = opts.by ?? 1;
        if (typeof by !== "number" || !Number.isFinite(by)) throw new TypeError("increment 'by' must be a number");
        const key = this.key(document);
        const base = this.baseItem(document, key, sensitive);
        delete base.PK;
        delete base.SK;
        const table = await this.store.table();
        let attributes: Item;
        try {
            attributes = await this.store.call(() => table.addCounter(key, String(field), by, base));
        } catch (err) {
            if (err instanceof ConditionFailed) throw new StateKindMismatch(`'${document}' is a JSON document, not a counter`);
            throw err;
        }
        this.store.count("PipelineStateWrite");
        this.store.recordWrite({
            scope: this.scope,
            name: document,
            group: this.group,
            revision: Number(attributes.revision ?? 0),
            size_bytes: 0,
            overflow: false,
        });
        return Number(attributes[COUNTER_PREFIX + String(field)] ?? 0);
    }
}

/** Read-only access to the pipeline's compound-trigger rows (`#TRIG` partition). */
export class TriggerStateReader {
    private readonly store: StateStore;
    private readonly pk: string;

    constructor(store: StateStore) {
        this.store = store;
        this.pk = triggerPk(store.block!.tenant_id, store.block!.pipeline_id);
    }

    async get(opts: { triggerInstanceId?: string; assetId?: string } = {}): Promise<Item | null> {
        const trigger = opts.triggerInstanceId || this.store.opts.triggerInstanceIds?.[0] || "";
        const asset = opts.assetId || this.store.opts.subjectAssetIds?.[0] || "";
        if (!trigger || !asset) throw new StateAccessDenied("trigger state needs a trigger instance id and an asset id");
        const table = await this.store.table();
        const item = await this.store.call(() => table.get({ PK: this.pk, SK: `TS#${trigger}#${asset}` }));
        this.store.count("PipelineStateRead");
        if (!item) return null;
        const { PK: _pk, SK: _sk, ...rest } = item;
        return rest;
    }

    async list(opts: { limit?: number; cursor?: string | null } = {}): Promise<{ rows: Item[]; cursor: string | null }> {
        const start = decodeCursor(opts.cursor ?? null);
        if (start && start.PK !== this.pk) throw new StateAccessDenied("state cursor names rows outside this scope");
        const table = await this.store.table();
        const page = await this.store.call(() =>
            table.query({
                pk: this.pk,
                beginsWith: "TS#",
                limit: Math.max(1, Math.min(MAX_LIST_LIMIT, Math.trunc(opts.limit ?? 100))),
                startKey: start ?? undefined,
            }),
        );
        this.store.count("PipelineStateRead");
        const rows = page.items.map(({ PK: _pk, SK: _sk, ...rest }) => rest);
        return { rows, cursor: encodeCursor(page.lastKey) };
    }
}
