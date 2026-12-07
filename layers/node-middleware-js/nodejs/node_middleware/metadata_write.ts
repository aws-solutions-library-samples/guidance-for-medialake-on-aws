/**
 * MetadataWriteClient — the JS peer of `medialake_node_core.metadata_write`.
 *
 * The versioned, lineage-carrying write paths of the two scope owners:
 *
 *   PATCH /v1/assets/{id}/metadata        (asset, grain=whole)
 *   POST  /v1/assets/{id}/segments        (asset, grain=segment; +/commit)
 *   PATCH /v1/entities/{id}/metadata      (entity)
 *
 * Every write carries the run (`createdByRunId` / `producedBy.runId`, stamped
 * from the node run id — a node author cannot mis-attribute a write) and, when
 * known, the prompt/model attribution (`generatedBy`; build it with
 * `resolveGeneratedBy`). The scope owner validates, gates and verifies the
 * run's true execution mode; this client only carries provenance.
 *
 * Contrast `AssetAccessor.updateMetadata`, which sends the USER-patch shape with
 * neither run nor prompt: a version written that way is attributed to the
 * node's service principal and links to nothing. That method is kept for
 * existing callers; pipeline writes belong here.
 */

import { signedFetch } from "./http.ts";
import { MetadataValidationError } from "./assets.ts";
import { toWireGeneratedBy, type GeneratedBy } from "./generation_attribution.ts";
import { normalizeContribution, type Contribution } from "./provenance.ts";

function cleanContributions(contributions: unknown[] | undefined): Contribution[] {
    return (contributions ?? [])
        .map((c) => normalizeContribution(c))
        .filter((c): c is Contribution => c !== undefined);
}

export interface MetadataWriteClientOptions {
    /** The current NodeRun id — stamped as `createdByRunId` on every write. */
    nodeRunId: string;
    tenantId: string;
    correlationId: string;
    assetServiceUrl?: string;
    /** Defaults to the asset URL: both scope owners sit behind one API. */
    entityServiceUrl?: string;
    fetchFn?: typeof fetch;
}

export interface NamespaceWriteOptions {
    namespace: string;
    value: Record<string, unknown>;
    confidence?: number;
    complianceStatus?: string;
    writeModeOverride?: string;
    generatedBy?: GeneratedBy | Record<string, unknown>;
    /** Provenance-contract contributions for the value (see provenance.ts resolveContributions). */
    contributions?: unknown[];
}

export interface NamespaceWriteResult {
    metaVersion: number | null;
    alias: string | null;
    complianceStatus: string | null;
    gateReason: string | null;
    effectiveWriteMode: string | null;
    provenanceVerified: boolean | null;
}

export interface SegmentWriteOptions {
    namespace: string;
    items: Array<Record<string, unknown>>;
    version?: number;
    commit?: boolean;
    confidence?: number;
    writeModeOverride?: string;
    modelId?: string;
    generatedBy?: GeneratedBy | Record<string, unknown>;
    /** Provenance-contract contributions for the version. */
    contributions?: unknown[];
}

export interface SegmentWriteResult {
    version: number | null;
    alias: string | null;
    segmentCount: number | null;
    segmentIds: string[];
    committed: boolean | null;
    gateReason: string | null;
    complianceStatus: string | null;
}

export class MetadataWriteClient {
    private readonly nodeRunId: string;
    private readonly tenantId: string;
    private readonly correlationId: string;
    private readonly assetUrl: string;
    private readonly entityUrl: string;
    private readonly fetchFn?: typeof fetch;

    constructor(opts: MetadataWriteClientOptions) {
        this.nodeRunId = opts.nodeRunId;
        this.tenantId = opts.tenantId;
        this.correlationId = opts.correlationId;
        this.assetUrl = (opts.assetServiceUrl ?? process.env.ASSET_SERVICE_URL ?? "").replace(/\/+$/, "");
        this.entityUrl = (
            opts.entityServiceUrl ??
            process.env.ENTITY_SERVICE_URL ??
            opts.assetServiceUrl ??
            process.env.ASSET_SERVICE_URL ??
            ""
        ).replace(/\/+$/, "");
        this.fetchFn = opts.fetchFn;
    }

    /** Versioned write to an asset-scoped namespace. */
    async writeAssetMetadata(assetId: string, opts: NamespaceWriteOptions): Promise<NamespaceWriteResult> {
        if (!this.assetUrl) throw new Error("MetadataWriteClient requires ASSET_SERVICE_URL for asset-scope writes.");
        return this.patch(`${this.assetUrl}/v1/assets/${assetId}/metadata`, opts);
    }

    /** Versioned write to an entity-scoped namespace. */
    async writeEntityMetadata(entityId: string, opts: NamespaceWriteOptions): Promise<NamespaceWriteResult> {
        if (!this.entityUrl) {
            throw new Error("MetadataWriteClient requires ENTITY_SERVICE_URL (or ASSET_SERVICE_URL) for entity-scope writes.");
        }
        return this.patch(`${this.entityUrl}/v1/entities/${entityId}/metadata`, opts);
    }

    /** Write 1..N segments of one namespace; `commit: false` stages an assembly. */
    async writeSegments(assetId: string, opts: SegmentWriteOptions): Promise<SegmentWriteResult> {
        if (!this.assetUrl) throw new Error("MetadataWriteClient requires ASSET_SERVICE_URL for segment-scope writes.");
        const body: Record<string, unknown> = {
            namespace: opts.namespace,
            items: opts.items,
            commit: opts.commit ?? true,
            producedBy: this.producedBy(opts.modelId, opts.generatedBy, opts.contributions),
        };
        if (opts.version !== undefined) body.version = opts.version;
        if (opts.confidence !== undefined) body.confidence = opts.confidence;
        if (opts.writeModeOverride !== undefined) body.writeModeOverride = opts.writeModeOverride;
        const data = await this.segmentsCall(`${this.assetUrl}/v1/assets/${assetId}/segments`, body);
        return {
            version: (data.version as number | undefined) ?? null,
            alias: (data.alias as string | undefined) ?? null,
            segmentCount: (data.segmentCount as number | undefined) ?? null,
            segmentIds: (data.segmentIds as string[] | undefined) ?? [],
            committed: (data.committed as boolean | undefined) ?? null,
            gateReason: (data.gateReason as string | undefined) ?? null,
            complianceStatus: (data.complianceStatus as string | undefined) ?? null,
        };
    }

    /** Publish an assembled candidate version — one alias flip. */
    async commitSegments(
        assetId: string,
        opts: Omit<SegmentWriteOptions, "items" | "commit"> & { version: number },
    ): Promise<Omit<SegmentWriteResult, "segmentIds" | "committed" | "complianceStatus">> {
        if (!this.assetUrl) throw new Error("MetadataWriteClient requires ASSET_SERVICE_URL for segment-scope writes.");
        const body: Record<string, unknown> = {
            namespace: opts.namespace,
            version: opts.version,
            producedBy: this.producedBy(opts.modelId, opts.generatedBy, opts.contributions),
        };
        if (opts.confidence !== undefined) body.confidence = opts.confidence;
        if (opts.writeModeOverride !== undefined) body.writeModeOverride = opts.writeModeOverride;
        const data = await this.segmentsCall(`${this.assetUrl}/v1/assets/${assetId}/segments/commit`, body);
        return {
            version: (data.version as number | undefined) ?? null,
            alias: (data.alias as string | undefined) ?? null,
            segmentCount: (data.segmentCount as number | undefined) ?? null,
            gateReason: (data.gateReason as string | undefined) ?? null,
        };
    }

    // ---- internals ------------------------------------------------------

    /**
     * `producedBy` for the two segment calls — the only callers; `writeAssetMetadata`
     * and `writeEntityMetadata` go through `patch`, which does not send this block.
     *
     * Only keys `ProducedByRequest` declares may be sent. That model is a
     * `BaseRequest`, so `extra="forbid"` turns an undeclared key into a 400 on the
     * whole batch rather than a dropped field, and it declares `runId`, `label`,
     * `generatedBy` and `contributions` — attribution was consolidated into
     * `contributions` by "One provenance stamp per metadata and segment version".
     *
     * `modelId` is therefore no longer sent at the top level: it rides inside
     * `generatedBy`, which declares it. Mirrors `_produced_by` in the Python
     * middleware, which had the same break plus a `pipelineId`; the two must agree
     * about this wire or one language's nodes fail where the other's pass.
     */
    private producedBy(modelId?: string, generatedBy?: unknown, contributions?: unknown[]): Record<string, unknown> {
        const producedBy: Record<string, unknown> = { runId: this.nodeRunId };
        const asBlock =
            generatedBy && typeof generatedBy === "object" && !Array.isArray(generatedBy)
                ? (generatedBy as Record<string, unknown>)
                : undefined;
        // camelCase deliberately: `toWireGeneratedBy` reads `modelId` before `model_id`,
        // so this is what makes an EXPLICIT model id win over the one the block already
        // carries — the precedence the top-level key used to have.
        const source = modelId ? { ...(asBlock ?? {}), modelId } : generatedBy;
        const block = toWireGeneratedBy(source);
        if (block) producedBy.generatedBy = block;
        const cleaned = cleanContributions(contributions);
        if (cleaned.length > 0) producedBy.contributions = cleaned;
        return producedBy;
    }

    private async patch(url: string, opts: NamespaceWriteOptions): Promise<NamespaceWriteResult> {
        const body: Record<string, unknown> = {
            namespace: opts.namespace,
            value: opts.value,
            createdByRunId: this.nodeRunId,
        };
        if (opts.confidence !== undefined) body.confidence = opts.confidence;
        if (opts.complianceStatus !== undefined) body.complianceStatus = opts.complianceStatus;
        if (opts.writeModeOverride !== undefined) body.writeModeOverride = opts.writeModeOverride;
        const block = toWireGeneratedBy(opts.generatedBy);
        if (block) body.generatedBy = block;
        const cleaned = cleanContributions(opts.contributions);
        if (cleaned.length > 0) body.contributions = cleaned;

        const resp = await this.request("PATCH", url, body);
        const data = await this.unwrap(resp, "Versioned metadata write");
        return {
            metaVersion: (data.metaVersion as number | undefined) ?? null,
            alias: (data.alias as string | undefined) ?? null,
            complianceStatus: (data.complianceStatus as string | undefined) ?? null,
            gateReason: (data.gateReason as string | undefined) ?? null,
            effectiveWriteMode: (data.effectiveWriteMode as string | undefined) ?? null,
            provenanceVerified: (data.provenanceVerified as boolean | undefined) ?? null,
        };
    }

    private async segmentsCall(url: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
        const resp = await this.request("POST", url, body);
        return this.unwrap(resp, "Segment write");
    }

    private async unwrap(resp: Response, what: string): Promise<Record<string, unknown>> {
        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }
        const error = (parsed.error as { message?: string; validationErrors?: unknown[] } | undefined) ?? {};
        if (resp.status === 422) {
            throw new MetadataValidationError(error.message ?? `${what} validation failed`, error.validationErrors ?? []);
        }
        if (!resp.ok) {
            throw new Error(`${what} failed with status ${resp.status}${error.message ? `: ${error.message}` : ""}`);
        }
        return (parsed.data as Record<string, unknown> | undefined) ?? {};
    }

    private async request(method: string, url: string, body: Record<string, unknown>): Promise<Response> {
        return signedFetch(
            url,
            {
                method,
                headers: {
                    "Content-Type": "application/json",
                    "X-Tenant-Id": this.tenantId,
                    "X-Correlation-Id": this.correlationId,
                },
                body: JSON.stringify(body),
            },
            { fetchFn: this.fetchFn, service: "execute-api" },
        );
    }
}
