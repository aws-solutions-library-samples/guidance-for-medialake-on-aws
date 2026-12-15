/**
 * The one shared reader of the `models-runtime` table for the Models Service.
 *
 * A runtime model is two parts: the Model's `descriptor` (the logical part: identity,
 * capability, `catalog`, placement) and each Deployment's `target_descriptor` (built by
 * the driver's `buildDescriptor`: endpoint, I/O prefixes, timeout, billing). Together
 * they replace `SAGEMAKER_ENDPOINT_MAP`, `ONNX_FUNCTION_ARNS` and the `AUDIO_MODEL_CATALOG` and
 * `ONNX_MODEL_CATALOG` environment catalogs.
 * Every consumer — the `internal-sagemaker` transport, the route chooser, catalog sync
 * and compute pricing — reads them through this module, so there is one parser and one
 * cache.
 *
 * STORAGE → TYPES
 * ---------------
 * The table is written only by the Python runtime (`runtime/infra/runtime_table.py`),
 * whose business fields are snake_case (AGENTS.md backend rule 12). This module maps
 * them to camelCase types, field by field, and validates as it goes: a malformed item is
 * a wiring fault ({@link RuntimeDescriptorError}), never a silently missing model. Two
 * nested maps keep the spelling the driver gave them — `target_descriptor.io` and
 * `.billing` are the `sagemaker-async` driver's own camelCase dicts — and
 * `target_descriptor.image_key` is a `{contract, architecture}` object, flattened here to
 * the `<contract>#<architecture>` form the Deployment item uses.
 * `__tests__/fixtures/runtime-descriptor.sample.json` is generated from the real Python
 * writers and parsed by this module's tests, so the mapping cannot drift.
 *
 * READS
 * -----
 * * By provider model id: `providerModelId` is derived from the revision-free `sourceKey`
 * so the key is recomputed, the `SOURCE#<sha256(sourceKey)>` uniqueness item
 *   names the installation (one `GetItem`), and the `MODEL#<installationId>` partition is
 *   read with one strongly consistent `Query` — exactly `RuntimeTable.read_model`.
 * * {@link RuntimeDescriptorClient.listHomeCatalog}: `RuntimeTable.catalog_at('home')` —
 *   a `Query` on `location-index` for the home Deployments, the non-`removed` ones'
 *   installations, then each partition. Never a `Scan`.
 *
 * CACHE
 * -----
 * At most 60 s, in Lambda memory, keyed by `providerModelId` and by `installationId`
 * (the TTL is the only freshness guarantee). Negative answers are cached for the
 * same window. A consumer that needs the newest state after an error can `invalidate`.
 */

import { createHash } from 'node:crypto';
import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import { DynamoDBDocumentClient, GetCommand, QueryCommand } from '@aws-sdk/lib-dynamodb';

/** Env var naming the `{prefix}-{env}-models-runtime` table. */
export const RUNTIME_TABLE_ENV = 'MODELS_RUNTIME_TABLE_NAME';
/** Consumers cache for at most 60 s. */
export const MAX_DESCRIPTOR_CACHE_TTL_MS = 60_000;
export const HOME_LOCATION_ID = 'home';
/** `table_schema.LOCATION_INDEX`. */
export const LOCATION_INDEX = 'location-index';

// ─── Types ───────────────────────────────────────────────────────────────

export type DeploymentStatus =
    | 'queued'
    | 'waiting_for_artifacts'
    | 'provisioning'
    | 'waiting_for_capacity'
    | 'ready'
    | 'updating'
    | 'draining'
    | 'removed'
    | 'failed'
    | 'cleanup_pending'
    | 'cleanup_abandoned';

export type ModelAggregateStatus =
    | 'installing'
    | 'ready'
    | 'degraded'
    | 'unavailable'
    | 'upgrading'
    | 'removing'
    | 'removed';

export interface SpeechCatalog {
    segmentTimestamps: boolean;
    wordTimestamps: boolean;
    diarization: 'none' | 'native' | 'separate';
    maxSpeakers: number | null;
    languages: string[];
    maxSinglePassSeconds: number | null;
}

/** `descriptor.catalog`: what catalog sync publishes for the Model. */
export interface ModelCatalog {
    displayName: string | null;
    license: string | null;
    modalities: { in: string[]; out: string[] };
    speech: SpeechCatalog | null;
    limits: { maxInputDurationSeconds: number | null };
    billing: { basis: string } | null;
    embedding: Record<string, unknown> | null;
    /** A vision model's graph contract: `{task, input_name, output_names, num_labels}`. */
    vision: Record<string, unknown> | null;
    /** A text-generation model's chat contract: `{context_length, max_model_len, max_output_tokens}`. */
    text: Record<string, unknown> | null;
    /** A segmentation model's contract: `{task, prompts, max_instances}` (sam-async). */
    segmentation: Record<string, unknown> | null;
    /** An upscaling model's contract: `{family, tasks, max_frames, max_scale}` (seedvr-async). */
    upscale: Record<string, unknown> | null;
    trust: string | null;
    /** The test-set evidence behind `trust: tested`, or null. */
    trustEvidence: Record<string, unknown> | null;
    /** Where the weights came from; null for a shipped package. */
    source: RuntimeModelSource | null;
    locations: string[];
}

/** `catalog.source` of a Hub installation: the repository and the full commit now served. */
export interface RuntimeModelSource {
    type: 'huggingface';
    repo: string;
    revision: string;
    variant: string;
    profile: string;
    adminImport: boolean;
    gated: boolean;
}

/** The Model part of the runtime descriptor. */
export interface ModelDescriptor {
    installationId: string;
    sourceKey: string;
    providerModelId: string;
    modelId: string;
    desiredVersion: string;
    capability: string;
    catalog: ModelCatalog;
    placement: { strategy: string; minReady: number };
    reusesOutputsFrom: string[];
}

export interface PlacementMember {
    locationId: string;
    profile: string;
    driver: string;
    imageKey: string;
    role: string;
    priority: number;
    weight: number;
}

export interface RuntimeModel {
    installationId: string;
    sourceKey: string;
    providerModelId: string;
    canonicalModelId: string;
    variant: string;
    displaySlug: string;
    desiredVersion: string;
    aggregateStatus: ModelAggregateStatus;
    statusReason: string | null;
    errorCode: string | null;
    placement: {
        policyVersion: number;
        strategy: string;
        minReady: number;
        members: PlacementMember[];
        /** `failover.mode`: `before-acceptance` lets `active-passive` route to a passive member. */
        failoverMode: string;
    };
    descriptor: ModelDescriptor | null;
}

/** `target_descriptor.io`: the async I/O contract (keys, not URIs) of one Deployment. */
export interface TargetIo {
    bucket: string;
    inputPrefix: string;
    outputPrefix: string;
    failurePrefix: string;
}

/** `target_descriptor.billing`: the facts that pick a rate, per Deployment. */
export interface TargetBilling {
    basis: string;
    instanceType?: string;
    region?: string;
    accountId?: string;
    [key: string]: string | undefined;
}

/** A Deployment's target descriptor, built by its driver's `buildDescriptor`. */
export interface TargetDescriptor {
    deploymentId: string;
    locationId: string;
    driverId: string;
    driverVersion: string;
    profile: string;
    version: string;
    mode: 'async' | 'sync';
    imageKey: string;
    endpointName: string | null;
    functionAliasArn: string | null;
    gateway: Record<string, string> | null;
    io: TargetIo | null;
    invocationTimeoutSeconds: number;
    billing: TargetBilling;
}

export interface RuntimeDeployment {
    installationId: string;
    deploymentId: string;
    locationId: string;
    profile: string;
    driverId: string;
    driverVersion: string;
    imageKey: string;
    currentVersion: string | null;
    desiredVersion: string;
    role: string;
    priority: number;
    weight: number;
    status: DeploymentStatus;
    statusReason: string | null;
    errorCode: string | null;
    physicalNames: Record<string, string>;
    targetDescriptor: TargetDescriptor | null;
}

/** One installation as the consumers see it: the Model and all its Deployments. */
export interface RuntimeModelView {
    model: RuntimeModel;
    deployments: RuntimeDeployment[];
}

/** `state/status.catalog_rows` row, plus the parsed parts the consumers read. */
export interface HomeCatalogRow {
    installationId: string;
    providerModelId: string;
    sourceKey: string;
    version: string;
    status: ModelAggregateStatus;
    locations: string[];
    deployments: {
        deploymentId: string;
        locationId: string;
        driverId: string;
        imageKey: string;
        status: DeploymentStatus;
    }[];
    model: RuntimeModel;
    /**
     * The live (non-`removed`) Deployments a caller can reach, with their target descriptors:
     * home's, and a satellite location's that names a gateway.
     */
    homeDeployments: RuntimeDeployment[];
}

/** A table item failed to parse: a wiring fault between the Python writer and this reader. */
export class RuntimeDescriptorError extends Error {
    readonly code = 'RUNTIME_DESCRIPTOR_INVALID';
    constructor(message: string) {
        super(message);
        this.name = 'RuntimeDescriptorError';
    }
}

// ─── Keys (mirrors runtime/infra/runtime_table.py and state/identity.py) ───────────────

export function modelPk(installationId: string): string {
    return `MODEL#${installationId}`;
}

export function sourcePk(sourceKey: string): string {
    return `SOURCE#${createHash('sha256').update(sourceKey, 'utf8').digest('hex')}`;
}

/**
 * The `sourceKey` a `providerModelId` was derived from (`identity.provider_model_id`).
 *
 * `huggingface/<repo>#<variant>` ← `hf:<repo>#<variant>`; `<model_id>` ←
 * `package:<model_id>#default`; `<model_id>#<variant>` ← `package:<model_id>#<variant>`.
 * Unambiguous because a package `model_id` cannot contain `/` or `#`. A provider ID, not
 * a physical name: nothing here parses a resource name.
 */
export function sourceKeyForProviderModelId(providerModelId: string): string {
    if (providerModelId.startsWith('huggingface/')) {
        const rest = providerModelId.slice('huggingface/'.length);
        const hash = rest.lastIndexOf('#');
        if (hash <= 0 || hash === rest.length - 1) {
            throw new RuntimeDescriptorError(
                `'${providerModelId}' is not huggingface/<repo>#<variant>`,
            );
        }
        return `hf:${rest}`;
    }
    const hash = providerModelId.indexOf('#');
    return hash === -1
        ? `package:${providerModelId}#default`
        : `package:${providerModelId.slice(0, hash)}#${providerModelId.slice(hash + 1)}`;
}

// ─── Parsing ─────────────────────────────────────────────────────────────

type Item = Record<string, unknown>;

class Fields {
    constructor(
        private readonly raw: Item,
        private readonly at: string,
    ) {}

    private fail(field: string, expected: string): never {
        throw new RuntimeDescriptorError(`${this.at}.${field} must be ${expected}`);
    }

    str(field: string): string {
        const v = this.raw[field];
        if (typeof v !== 'string' || v.length === 0) this.fail(field, 'a non-empty string');
        return v;
    }

    optStr(field: string): string | null {
        const v = this.raw[field];
        if (v === undefined || v === null) return null;
        if (typeof v !== 'string') this.fail(field, 'a string or null');
        return v;
    }

    int(field: string, fallback?: number): number {
        const v = this.raw[field];
        if (v === undefined && fallback !== undefined) return fallback;
        if (typeof v !== 'number' || !Number.isInteger(v)) this.fail(field, 'an integer');
        return v;
    }

    optPositiveInt(field: string): number | null {
        const v = this.raw[field];
        if (v === undefined || v === null) return null;
        if (typeof v !== 'number' || !Number.isInteger(v) || v <= 0) {
            this.fail(field, 'a positive integer or null');
        }
        return v;
    }

    bool(field: string): boolean {
        const v = this.raw[field];
        if (typeof v !== 'boolean') this.fail(field, 'a boolean');
        return v;
    }

    strings(field: string, fallback?: string[]): string[] {
        const v = this.raw[field];
        if (v === undefined && fallback !== undefined) return fallback;
        if (!Array.isArray(v) || !v.every((s) => typeof s === 'string')) {
            this.fail(field, 'an array of strings');
        }
        return v as string[];
    }

    obj(field: string): Fields {
        const v = this.raw[field];
        if (typeof v !== 'object' || v === null || Array.isArray(v)) this.fail(field, 'an object');
        return new Fields(v as Item, `${this.at}.${field}`);
    }

    optObj(field: string): Fields | null {
        const v = this.raw[field];
        return v === undefined || v === null ? null : this.obj(field);
    }

    stringMap(field: string): Record<string, string> {
        const v = this.raw[field];
        if (v === undefined || v === null) return {};
        if (typeof v !== 'object' || Array.isArray(v)) this.fail(field, 'a map of strings');
        const out: Record<string, string> = {};
        for (const [k, s] of Object.entries(v as Item)) {
            if (typeof s !== 'string') this.fail(`${field}.${k}`, 'a string');
            out[k] = s;
        }
        return out;
    }

    value(field: string): unknown {
        return this.raw[field];
    }
}

const DIARIZATION = new Set(['none', 'native', 'separate']);

function parseSpeech(f: Fields): SpeechCatalog {
    const diarization = f.str('diarization');
    if (!DIARIZATION.has(diarization)) {
        throw new RuntimeDescriptorError(`speech.diarization '${diarization}' is not none|native|separate`);
    }
    const languages = f.strings('languages');
    if (languages.length === 0) throw new RuntimeDescriptorError('speech.languages must not be empty');
    return {
        segmentTimestamps: f.bool('segment_timestamps'),
        wordTimestamps: f.bool('word_timestamps'),
        diarization: diarization as SpeechCatalog['diarization'],
        maxSpeakers: f.optPositiveInt('max_speakers'),
        languages,
        maxSinglePassSeconds: f.optPositiveInt('max_single_pass_seconds'),
    };
}

/** `Model.descriptor` (snake_case storage) → {@link ModelDescriptor}. */
export function parseModelDescriptor(raw: unknown, at = 'descriptor'): ModelDescriptor {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
        throw new RuntimeDescriptorError(`${at} must be an object`);
    }
    const f = new Fields(raw as Item, at);
    const catalog = f.obj('catalog');
    const modalities = catalog.optObj('modalities');
    const speech = catalog.optObj('speech');
    const limits = catalog.optObj('limits');
    const billing = catalog.optObj('billing');
    const embedding = catalog.value('embedding');
    const placement = f.obj('placement');
    return {
        installationId: f.str('installation_id'),
        sourceKey: f.str('source_key'),
        providerModelId: f.str('provider_model_id'),
        modelId: f.str('model_id'),
        desiredVersion: f.str('desired_version'),
        capability: f.str('capability'),
        catalog: {
            displayName: catalog.optStr('display_name'),
            license: catalog.optStr('license'),
            modalities: {
                in: modalities ? modalities.strings('in', []) : [],
                out: modalities ? modalities.strings('out', []) : [],
            },
            speech: speech ? parseSpeech(speech) : null,
            limits: {
                maxInputDurationSeconds: limits ? limits.optPositiveInt('max_input_duration_seconds') : null,
            },
            billing: billing ? { basis: billing.str('basis') } : null,
            embedding:
                typeof embedding === 'object' && embedding !== null && !Array.isArray(embedding)
                    ? (embedding as Record<string, unknown>)
                    : null,
            vision: plainObject(catalog.value('vision')),
            text: plainObject(catalog.value('text')),
            segmentation: plainObject(catalog.value('segmentation')),
            upscale: plainObject(catalog.value('upscale')),
            trust: catalog.optStr('trust'),
            trustEvidence: plainObject(catalog.value('trust_evidence')),
            source: parseSource(catalog.optObj('source')),
            locations: catalog.strings('locations', []),
        },
        placement: { strategy: placement.str('strategy'), minReady: placement.int('min_ready', 1) },
        reusesOutputsFrom: f.strings('reuses_outputs_from', []),
    };
}

function plainObject(raw: unknown): Record<string, unknown> | null {
    return typeof raw === 'object' && raw !== null && !Array.isArray(raw)
        ? (raw as Record<string, unknown>)
        : null;
}

function parseSource(source: Fields | null): RuntimeModelSource | null {
    if (!source) return null;
    const type = source.str('type');
    if (type !== 'huggingface') {
        throw new RuntimeDescriptorError(`catalog.source.type '${type}' is not huggingface`);
    }
    const revision = source.str('revision');
    if (!/^[0-9a-f]{40}$/.test(revision)) {
        throw new RuntimeDescriptorError('catalog.source.revision must be a full commit SHA');
    }
    return {
        type,
        repo: source.str('repo'),
        revision,
        variant: source.str('variant'),
        profile: source.str('profile'),
        adminImport: source.bool('admin_import'),
        gated: source.bool('gated'),
    };
}

function parseImageKey(raw: unknown, at: string): string {
    if (typeof raw === 'string' && /^[^#]+#(amd64|arm64)$/.test(raw)) return raw;
    if (typeof raw === 'object' && raw !== null) {
        const f = new Fields(raw as Item, at);
        return `${f.str('contract')}#${f.str('architecture')}`;
    }
    throw new RuntimeDescriptorError(`${at} must be <contract>#<architecture> or {contract, architecture}`);
}

/** `Deployment.target_descriptor` (`TargetDescriptor.model_dump`) → {@link TargetDescriptor}. */
export function parseTargetDescriptor(raw: unknown, at = 'target_descriptor'): TargetDescriptor {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
        throw new RuntimeDescriptorError(`${at} must be an object`);
    }
    const f = new Fields(raw as Item, at);
    const mode = f.str('mode');
    if (mode !== 'async' && mode !== 'sync') {
        throw new RuntimeDescriptorError(`${at}.mode '${mode}' is not async|sync`);
    }
    const timeout = f.int('invocation_timeout_seconds');
    if (timeout <= 0) throw new RuntimeDescriptorError(`${at}.invocation_timeout_seconds must be > 0`);
    const io = f.optObj('io');
    const gateway = f.value('gateway');
    return {
        deploymentId: f.str('deployment_id'),
        locationId: f.str('location_id'),
        driverId: f.str('driver_id'),
        driverVersion: f.str('driver_version'),
        profile: f.str('profile'),
        version: f.str('version'),
        mode,
        imageKey: parseImageKey(f.value('image_key'), `${at}.image_key`),
        endpointName: f.optStr('endpoint_name'),
        functionAliasArn: f.optStr('function_alias_arn'),
        gateway: gateway === null || gateway === undefined ? null : f.stringMap('gateway'),
        // The driver's own camelCase keys (`IoPaths.descriptor()`).
        io: io
            ? {
                  bucket: io.str('bucket'),
                  inputPrefix: io.str('inputPrefix'),
                  outputPrefix: io.str('outputPrefix'),
                  failurePrefix: io.str('failurePrefix'),
              }
            : null,
        invocationTimeoutSeconds: timeout,
        billing: { ...f.stringMap('billing'), basis: f.obj('billing').str('basis') },
    };
}

const DEPLOYMENT_STATUSES = new Set<string>([
    'queued',
    'waiting_for_artifacts',
    'provisioning',
    'waiting_for_capacity',
    'ready',
    'updating',
    'draining',
    'removed',
    'failed',
    'cleanup_pending',
    'cleanup_abandoned',
]);

const MODEL_STATUSES = new Set<string>([
    'installing',
    'ready',
    'degraded',
    'unavailable',
    'upgrading',
    'removing',
    'removed',
]);

/** A `deployment` item of the partition → {@link RuntimeDeployment}. */
export function parseDeployment(item: Item): RuntimeDeployment {
    const at = `Deployment ${String(item.SK ?? item.deployment_id ?? '?')}`;
    const f = new Fields(item, at);
    const status = f.str('status');
    if (!DEPLOYMENT_STATUSES.has(status)) {
        throw new RuntimeDescriptorError(`${at}.status '${status}' is not a Deployment status`);
    }
    const target = f.value('target_descriptor');
    return {
        installationId: f.str('installation_id'),
        deploymentId: f.str('deployment_id'),
        locationId: f.str('location_id'),
        profile: f.str('profile'),
        driverId: f.str('driver_id'),
        driverVersion: f.str('driver_version'),
        imageKey: parseImageKey(f.value('image_key'), `${at}.image_key`),
        currentVersion: f.optStr('current_version'),
        desiredVersion: f.str('desired_version'),
        role: f.optStr('role') ?? 'active',
        priority: f.int('priority', 0),
        weight: f.int('weight', 1),
        status: status as DeploymentStatus,
        statusReason: f.optStr('status_reason'),
        errorCode: f.optStr('error_code'),
        physicalNames: f.stringMap('physical_names'),
        targetDescriptor:
            target === undefined || target === null
                ? null
                : parseTargetDescriptor(target, `${at}.target_descriptor`),
    };
}

/** The `model` item of the partition → {@link RuntimeModel}. */
export function parseModel(item: Item): RuntimeModel {
    const at = `Model ${String(item.PK ?? item.installation_id ?? '?')}`;
    const f = new Fields(item, at);
    const status = f.str('aggregate_status');
    if (!MODEL_STATUSES.has(status)) {
        throw new RuntimeDescriptorError(`${at}.aggregate_status '${status}' is not a Model status`);
    }
    const placement = f.obj('placement');
    const members = placement.value('members');
    const descriptor = f.value('descriptor');
    return {
        installationId: f.str('installation_id'),
        sourceKey: f.str('source_key'),
        providerModelId: f.str('provider_model_id'),
        canonicalModelId: f.str('canonical_model_id'),
        variant: f.str('variant'),
        displaySlug: f.str('display_slug'),
        desiredVersion: f.str('desired_version'),
        aggregateStatus: status as ModelAggregateStatus,
        statusReason: f.optStr('status_reason'),
        errorCode: f.optStr('error_code'),
        placement: {
            policyVersion: placement.int('policy_version', 1),
            strategy: placement.str('strategy'),
            minReady: placement.int('min_ready', 1),
            members: (Array.isArray(members) ? members : []).map((m, i) => {
                const mf = new Fields(m as Item, `${at}.placement.members[${i}]`);
                return {
                    locationId: mf.str('location_id'),
                    profile: mf.str('profile'),
                    driver: mf.str('driver'),
                    imageKey: mf.str('image_key'),
                    role: mf.optStr('role') ?? 'active',
                    priority: mf.int('priority', 0),
                    weight: mf.int('weight', 1),
                };
            }),
            failoverMode: (() => {
                const fo = placement.value('failover');
                return fo && typeof fo === 'object' && typeof (fo as Item).mode === 'string'
                    ? String((fo as Item).mode)
                    : 'none';
            })(),
        },
        descriptor:
            descriptor === undefined || descriptor === null
                ? null
                : parseModelDescriptor(descriptor, `${at}.descriptor`),
    };
}

/** One partition's items → the view; null when it holds no `model` item. */
export function parsePartition(items: readonly Item[]): RuntimeModelView | null {
    const modelItem = items.find((i) => i.item_kind === 'model');
    if (!modelItem) return null;
    const deployments = items
        .filter((i) => i.item_kind === 'deployment')
        .map(parseDeployment)
        .sort((a, b) => a.deploymentId.localeCompare(b.deploymentId));
    return { model: parseModel(modelItem), deployments };
}

/** `state/status.catalog_rows` for one location, over a parsed view. */
/**
 * A catalog row for a Model: its live Deployments that a caller can reach. Home's are called
 * directly; a satellite location's only through the gateway its descriptor names.
 */
export function catalogRow(view: RuntimeModelView, locationId?: string): HomeCatalogRow {
    const live = view.deployments.filter(
        (d) =>
            d.status !== 'removed' &&
            (locationId !== undefined
                ? d.locationId === locationId
                : d.locationId === HOME_LOCATION_ID || Boolean(d.targetDescriptor?.gateway?.functionArn)),
    );
    return {
        installationId: view.model.installationId,
        providerModelId: view.model.providerModelId,
        sourceKey: view.model.sourceKey,
        version: view.model.desiredVersion,
        status: view.model.aggregateStatus,
        locations: [...new Set(live.map((d) => d.locationId))].sort(),
        deployments: live.map((d) => ({
            deploymentId: d.deploymentId,
            locationId: d.locationId,
            driverId: d.driverId,
            imageKey: d.imageKey,
            status: d.status,
        })),
        model: view.model,
        homeDeployments: live,
    };
}

// ─── Table port ──────────────────────────────────────────────────────────

/** The two reads this client makes. A seam: production is the DocumentClient below. */
export interface RuntimeTableReader {
    getItem(pk: string, sk: string): Promise<Item | undefined>;
    /** One paginated `Query`; returns every page. */
    query(input: {
        indexName?: string;
        keyCondition: string;
        values: Record<string, string>;
        consistentRead?: boolean;
    }): Promise<Item[]>;
}

/** {@link RuntimeTableReader} over the DynamoDB DocumentClient (snake_case items as-is). */
export function documentClientReader(
    tableName: string,
    client: DynamoDBDocumentClient = DynamoDBDocumentClient.from(new DynamoDBClient({})),
): RuntimeTableReader {
    return {
        async getItem(pk, sk) {
            const out = await client.send(
                new GetCommand({ TableName: tableName, Key: { PK: pk, SK: sk }, ConsistentRead: true }),
            );
            return out.Item as Item | undefined;
        },
        async query({ indexName, keyCondition, values, consistentRead }) {
            const items: Item[] = [];
            let start: Record<string, unknown> | undefined;
            do {
                const page = await client.send(
                    new QueryCommand({
                        TableName: tableName,
                        ...(indexName ? { IndexName: indexName } : {}),
                        KeyConditionExpression: keyCondition,
                        ExpressionAttributeValues: values,
                        ...(consistentRead ? { ConsistentRead: true } : {}),
                        ...(start ? { ExclusiveStartKey: start } : {}),
                    }),
                );
                items.push(...((page.Items ?? []) as Item[]));
                start = page.LastEvaluatedKey as Record<string, unknown> | undefined;
            } while (start);
            return items;
        },
    };
}

// ─── The client ──────────────────────────────────────────────────────────

/** A location as the route chooser reads it (`application/route-chooser.ts`). */
export interface RouteLocation {
    locationId: string;
    status: string;
    jurisdictions: readonly string[];
}

interface Cached<T> {
    value: T;
    expiresAt: number;
}

export class RuntimeDescriptorClient {
    private readonly ttlMs: number;
    private readonly now: () => number;
    private readonly byProvider = new Map<string, Cached<RuntimeModelView | null>>();
    private readonly byInstallation = new Map<string, Cached<RuntimeModelView | null>>();
    private homeCatalog: Cached<HomeCatalogRow[]> | null = null;
    private locationsCache: Cached<Map<string, RouteLocation>> | null = null;

    constructor(
        private readonly reader: RuntimeTableReader,
        opts: { ttlMs?: number; now?: () => number } = {},
    ) {
        // Clamped: a longer TTL would break the only freshness guarantee (drain relies on it).
        this.ttlMs = Math.min(Math.max(opts.ttlMs ?? MAX_DESCRIPTOR_CACHE_TTL_MS, 0), MAX_DESCRIPTOR_CACHE_TTL_MS);
        this.now = opts.now ?? Date.now;
    }

    private fresh<T>(entry: Cached<T> | undefined | null): entry is Cached<T> {
        return entry !== undefined && entry !== null && entry.expiresAt > this.now();
    }

    private remember(view: RuntimeModelView | null, keys: { providerModelId?: string; installationId?: string }) {
        const entry = { value: view, expiresAt: this.now() + this.ttlMs };
        const pmid = view?.model.providerModelId ?? keys.providerModelId;
        const iid = view?.model.installationId ?? keys.installationId;
        if (pmid) this.byProvider.set(pmid, entry);
        if (iid) this.byInstallation.set(iid, entry);
    }

    /** `RuntimeTable.read_model`: one strongly consistent Query on the partition. */
    private async readPartition(installationId: string): Promise<RuntimeModelView | null> {
        const items = await this.reader.query({
            keyCondition: 'PK = :pk',
            values: { ':pk': modelPk(installationId) },
            consistentRead: true,
        });
        return parsePartition(items);
    }

    /** The installation behind a provider model id, or null when it is not installed. */
    async byProviderModelId(providerModelId: string): Promise<RuntimeModelView | null> {
        const cached = this.byProvider.get(providerModelId);
        if (this.fresh(cached)) return cached.value;
        const source = await this.reader.getItem(
            sourcePk(sourceKeyForProviderModelId(providerModelId)),
            'INSTALLATION',
        );
        const installationId = typeof source?.installation_id === 'string' ? source.installation_id : null;
        const view = installationId ? await this.readPartition(installationId) : null;
        if (view && view.model.providerModelId !== providerModelId) {
            throw new RuntimeDescriptorError(
                `SOURCE item for '${providerModelId}' points to installation ${view.model.installationId}, ` +
                    `whose providerModelId is '${view.model.providerModelId}'`,
            );
        }
        this.remember(view, { providerModelId });
        return view;
    }

    async byInstallationId(installationId: string): Promise<RuntimeModelView | null> {
        const cached = this.byInstallation.get(installationId);
        if (this.fresh(cached)) return cached.value;
        const view = await this.readPartition(installationId);
        this.remember(view, { installationId });
        return view;
    }

    /**
     * `RuntimeTable.catalog_at('home')`: one catalog row per Model with a live home
     * Deployment. `location-index` Query (`location_id = home`, `item_kind = deployment`),
     * non-`removed` rows' installations in sorted order, then each partition.
     */
    async listHomeCatalog(): Promise<HomeCatalogRow[]> {
        if (this.fresh(this.homeCatalog)) return this.homeCatalog.value;
        // Home and every satellite location (the `LOCATIONS` listing partition).
        const satellites = await this.reader.query({
            keyCondition: 'PK = :pk',
            values: { ':pk': 'LOCATIONS' },
        });
        const locationIds = [
            HOME_LOCATION_ID,
            ...satellites
                .map((r) => r.location_id)
                .filter((id): id is string => typeof id === 'string'),
        ];
        const rows: Item[] = [];
        for (const locationId of locationIds) {
            rows.push(
                ...(await this.reader.query({
                    indexName: LOCATION_INDEX,
                    keyCondition: 'location_id = :l AND item_kind = :k',
                    values: { ':l': locationId, ':k': 'deployment' },
                })),
            );
        }
        const installationIds = [
            ...new Set(
                rows
                    .filter((r) => r.status !== 'removed')
                    .map((r) => r.installation_id)
                    .filter((id): id is string => typeof id === 'string'),
            ),
        ].sort();
        const out: HomeCatalogRow[] = [];
        for (const installationId of installationIds) {
            const view = await this.readPartition(installationId);
            this.remember(view, { installationId });
            if (!view) continue;
            const row = catalogRow(view);
            if (row.homeDeployments.length > 0) out.push(row);
        }
        this.homeCatalog = { value: out, expiresAt: this.now() + this.ttlMs };
        return out;
    }

    /**
     * Every location's status and declared jurisdictions: `home` plus the
     * `LOCATIONS` listing partition, each read from its `LOCATION#<id>` item. Cached like
     * the descriptors.
     */
    async locations(): Promise<Map<string, RouteLocation>> {
        if (this.fresh(this.locationsCache)) return this.locationsCache.value;
        const listed = await this.reader.query({
            keyCondition: 'PK = :pk',
            values: { ':pk': 'LOCATIONS' },
        });
        const ids = [
            HOME_LOCATION_ID,
            ...listed.map((r) => r.location_id).filter((id): id is string => typeof id === 'string'),
        ];
        const out = new Map<string, RouteLocation>();
        for (const id of [...new Set(ids)]) {
            const item = await this.reader.getItem(`LOCATION#${id}`, 'LOCATION');
            if (!item) continue;
            const residency = (item.residency ?? {}) as { jurisdictions?: unknown };
            const jurisdictions = Array.isArray(residency.jurisdictions)
                ? residency.jurisdictions.filter((j): j is string => typeof j === 'string')
                : [];
            out.set(id, {
                locationId: id,
                status: typeof item.status === 'string' ? item.status : 'unknown',
                jurisdictions,
            });
        }
        this.locationsCache = { value: out, expiresAt: this.now() + this.ttlMs };
        return out;
    }

    /** Drop cached answers (all, or one installation/provider model). */
    invalidate(key?: { providerModelId?: string; installationId?: string }): void {
        if (!key) {
            this.byProvider.clear();
            this.byInstallation.clear();
            this.homeCatalog = null;
            this.locationsCache = null;
            return;
        }
        if (key.providerModelId) this.byProvider.delete(key.providerModelId);
        if (key.installationId) this.byInstallation.delete(key.installationId);
        this.homeCatalog = null;
    }
}

// ─── The shared instance ─────────────────────────────────────────────────

let shared: RuntimeDescriptorClient | null | undefined;

/**
 * The process-wide client, or null when this deployment has no runtime table wired
 * (`MODELS_RUNTIME_TABLE_NAME` unset). Callers decide what null means: the invocation
 * path treats it as a wiring fault, catalog sync as "no runtime models yet".
 */
export function runtimeDescriptors(): RuntimeDescriptorClient | null {
    if (shared === undefined) {
        const table = process.env[RUNTIME_TABLE_ENV];
        shared = table ? new RuntimeDescriptorClient(documentClientReader(table)) : null;
    }
    return shared;
}

/** Test seam: install a client (or null), or `undefined` to re-read the environment. */
export function _setRuntimeDescriptors(client: RuntimeDescriptorClient | null | undefined): void {
    shared = client;
}
