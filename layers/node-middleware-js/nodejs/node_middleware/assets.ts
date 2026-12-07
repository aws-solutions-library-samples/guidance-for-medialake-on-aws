/**
 * Tenant-scoped asset accessor for Media Lake pipeline nodes (JS/TS).
 *
 * Mirrors the Python AssetAccessor (node_middleware/assets.py) so TS nodes
 * can resolve, register, and reclassify asset representations without
 * hand-rolling fetch calls.
 *
 * Signing is delegated to the shared signedFetch helper (./http.ts).
 * All requests carry SigV4 auth + X-Tenant-Id + X-Correlation-Id headers.
 *
 * Wire contract:
 * - Request bodies: camelCase JSON; optional fields omitted when not provided.
 * - Responses: {"data": {...}} envelope with camelCase keys.
 * - resolveSubject refusal → throws a TYPED error naming which refusal it was.
 * - reclassify 422 → throws PurposeForbidden
 *
 * The old `resolve(assetId, {purpose})` returning `availability: "pending"` is
 * GONE. It collapsed "still transcoding", "archived in Glacier", "you are not
 * allowed", "no such representation" and "several tracks, pick one" into a single
 * indistinguishable value, so every caller either retried forever or gave up — and
 * one of them probed the event payload for a URI instead, which is the bug this
 * refactor exists to remove.
 */

import { signedFetch } from "./http.ts";

/** One component of a resolved subject, with its location. */
export interface ResolvedComponent {
    componentId: string;
    role: string;
    kind?: string | null;
    format?: string | null;
    uri?: string | null;
    signedUrl?: string | null;
    delivery?: string | null;
    storageClass?: string | null;
    storageStatus?: string | null;
    /**
     * The multipart upload still producing these bytes, when `storageStatus` is
     * `receiving` (S3 GetPart first-part intake). Only resolved for a caller that
     * passed `constraints.allowReceiving`; the caller reads arrived parts itself.
     */
    uploadId?: string | null;
    /**
     * Frame/segment addressing for a sequence component
     * ({prefix, template, index, start, end, rate}). This is why a
     * forty-thousand-frame sequence is ONE component, not forty thousand.
     */
    sequence?: Record<string, unknown> | null;
}

/**
 * The asset a node was handed, resolved to a representation and its components.
 *
 * `components` is ALWAYS an array — length 1 for a single file — so a handler
 * never branches on structure to read its own input.
 */
export interface ResolvedSubject {
    assetId: string;
    representationId: string;
    /** The purpose that actually matched, which may not be the first one asked for. */
    purpose: string;
    /** The ordered accepts list as requested, for error messages. */
    purposeRequested: string[];
    structure: string;
    components: ResolvedComponent[];
    primaryComponentId: string | null;
    /** The id of the representation version that won. */
    versionId: string | null;
    /** The winning representation's content hash (may be absent on legacy rows). */
    contentHash: string | null;
    /**
     * The source representation version the run was started for, when the trigger pinned
     * one. Set by the middleware, not the resolver.
     */
    sourcePin: { representationId: string; versionId: string } | null;
    /** For a derivative: the source version it was made from (its slot). */
    sourceVersionId: string | null;
    /** The entry-point component; throws SubjectAmbiguous when there is no single one. */
    primary(): ResolvedComponent;
    component(componentId: string): ResolvedComponent;
    /** Every component whose role is, or discriminates, `slot`. */
    byRole(slot: string): ResolvedComponent[];
    /** A signed URL for one component, minting them all on first call. */
    url(componentId?: string): Promise<string | null>;
}

/** Base class for every resolve refusal. Never thrown directly. */
export class SubjectUnavailable extends Error {
    assetId: string;
    accepts: string[];
    constructor(message: string, assetId: string, accepts: string[]) {
        super(message);
        this.name = "SubjectUnavailable";
        this.assetId = assetId;
        this.accepts = accepts;
    }
}

/** Nothing matched the accepts list. */
export class SubjectUnresolved extends SubjectUnavailable {
    constructor(message: string, assetId: string, accepts: string[]) {
        super(message, assetId, accepts);
        this.name = "SubjectUnresolved";
    }
}

/** Matched, but the bytes are in cold storage and need a restore first. */
export class SubjectArchived extends SubjectUnavailable {
    constructor(message: string, assetId: string, accepts: string[]) {
        super(message, assetId, accepts);
        this.name = "SubjectArchived";
    }
}

/** Several components and no single entry point — ask for components:"all". */
export class SubjectAmbiguous extends SubjectUnavailable {
    constructor(message: string, assetId: string, accepts: string[]) {
        super(message, assetId, accepts);
        this.name = "SubjectAmbiguous";
    }
}

/** The caller is not permitted to read this asset. */
export class SubjectDenied extends SubjectUnavailable {
    constructor(message: string, assetId: string, accepts: string[]) {
        super(message, assetId, accepts);
        this.name = "SubjectDenied";
    }
}

/**
 * The Asset Service itself failed (5xx): the subject's availability is UNKNOWN,
 * not absent. Distinct from `SubjectUnresolved` (a fact about the asset, so
 * permanent) because this is a fact about the service, so worth a retry.
 * Mirrors Python's `SubjectServiceError`.
 */
export class SubjectServiceError extends SubjectUnavailable {
    status: number;
    constructor(message: string, assetId: string, accepts: string[], status: number) {
        super(message, assetId, accepts);
        this.name = "SubjectServiceError";
        this.status = status;
    }
}

export class PurposeForbidden extends Error {
    constructor(message: string) {
        super(message);
        this.name = "PurposeForbidden";
    }
}

export class MetadataValidationError extends Error {
    validationErrors: unknown[];
    constructor(message: string, validationErrors: unknown[]) {
        super(message);
        this.name = "MetadataValidationError";
        this.validationErrors = validationErrors;
    }
}

interface AssetAccessorOptions {
    assetServiceUrl: string | undefined;
    tenantId: string;
    correlationId: string;
    /** Injectable transport for tests; defaults to global fetch via signedFetch. */
    fetchFn?: typeof fetch;
}

interface ResolveSubjectOptions {
    /**
     * Ordered preference list of `type/subtype` purposes, or bare types standing
     * for all of their subtypes. The first entry with an eligible representation
     * wins, and the result names which one did.
     */
    accepts: string[];
    /** "primary" for the entry-point component, "all" for every component. */
    components?: "primary" | "all";
    constraints?: Record<string, unknown>;
    region?: string;
}

interface RegisterRepresentationOptions {
    purposes: string[];
    structure: string;
    technical: Record<string, unknown>;
    derivedFrom?: Record<string, unknown>;
    components: Array<Record<string, unknown>>;
    producedBy?: Record<string, unknown>;
}

interface ReclassifyRepresentationOptions {
    assetId: string;
    representationId: string;
    addPurposes: string[];
    removePurposes?: string[];
    technical?: Record<string, unknown>;
    status?: string;
}

export class AssetAccessor {
    private readonly baseUrl: string;
    private readonly tenantId: string;
    private readonly correlationId: string;
    private readonly fetchFn?: typeof fetch;
    /**
     * The source version this run was started for, set by the middleware for the
     * run's one subject asset (`sourcePinAssetId`). A resolve of that asset reads the
     * generation that belongs to it, and a derivative registered from that
     * representation records the version it was made from.
     */
    sourcePin: { representationId: string; versionId: string } | null = null;
    sourcePinAssetId: string | null = null;

    constructor(opts: AssetAccessorOptions) {
        this.baseUrl = (opts.assetServiceUrl ?? "").replace(/\/+$/, "");
        this.tenantId = opts.tenantId;
        this.correlationId = opts.correlationId;
        this.fetchFn = opts.fetchFn;
    }

    /**
     * Resolve an asset to a representation and its components.
     *
     * Calls POST /v1/assets/{assetId}/resolve with `sign: false`, so the inventory
     * costs no signing. The first `url()` call re-resolves once WITH signing and
     * memoizes the result — a node that touches one of forty components does not
     * pay to mint forty URLs, and a long-running node does not hold URLs minted
     * fifteen minutes before use.
     *
     * @throws SubjectUnresolved nothing matched `accepts`
     * @throws SubjectArchived   matched but cold; needs a restore
     * @throws SubjectAmbiguous  several components, no single entry point
     * @throws SubjectDenied     not permitted to read this asset
     */
    async resolveSubject(
        assetId: string,
        opts: ResolveSubjectOptions,
    ): Promise<ResolvedSubject> {
        this.assertConfigured();

        const accepts = opts.accepts ?? [];
        const componentsMode = opts.components ?? "primary";

        const data = await this.postResolve(assetId, accepts, componentsMode, opts, false);

        const rawComponents = Array.isArray(data.components)
            ? (data.components as Array<Record<string, unknown>>)
            : [];
        // The resolver preserves the component subtree's OWN key names — they are
        // producer-declared, so they stay snake_case while the envelope around them
        // (representationId / primaryComponentId / componentCount) is camelCase. The
        // location fields live nested under `location`, not flat on the component.
        //
        // Reading `componentId` and a flat `uri` here yielded "" and null for EVERY
        // component, so `primary()` could never match `primaryComponentId` and threw
        // "component comp-x is not part of rep-y" — a message that reads like the
        // service returned something inconsistent when the parsing was simply wrong.
        // Python's `_component_from_wire` reads it straight through and says so in a
        // comment; this is the same mapping.
        const components: ResolvedComponent[] = rawComponents.map((c) => {
            const location = (c.location as Record<string, unknown> | undefined) ?? {};
            return {
                componentId: String(c.component_id ?? ""),
                role: String(c.role ?? ""),
                kind: (c.kind as string | undefined) ?? null,
                format: (c.format as string | undefined) ?? null,
                uri: (location.uri as string | undefined) ?? null,
                signedUrl: (location.signed_url as string | undefined) ?? null,
                delivery: (location.delivery as string | undefined) ?? null,
                storageClass: (location.storage_class as string | undefined) ?? null,
                storageStatus: (location.storage_status as string | undefined) ?? null,
                uploadId: (location.upload_id as string | undefined) ?? null,
                sequence: (c.sequence as Record<string, unknown> | undefined) ?? null,
            };
        });

        const primaryComponentId = (data.primaryComponentId as string | undefined) ?? null;
        const self = this;
        let signed = false;

        const subject: ResolvedSubject = {
            assetId,
            representationId: String(data.representationId ?? ""),
            purpose: String(data.purpose ?? ""),
            purposeRequested: accepts,
            structure: String(data.structure ?? ""),
            components,
            primaryComponentId,
            versionId: data.versionId ? String(data.versionId) : null,
            contentHash: data.contentHash ? String(data.contentHash) : null,
            sourcePin: null,
            sourceVersionId: data.sourceVersionId ? String(data.sourceVersionId) : null,

            primary(): ResolvedComponent {
                if (primaryComponentId === null) {
                    throw new SubjectAmbiguous(
                        `representation ${subject.representationId} of asset ${assetId} ` +
                            `(${subject.structure}) has ${components.length} components and no ` +
                            "single entry point; read .components instead",
                        assetId,
                        accepts,
                    );
                }
                return subject.component(primaryComponentId);
            },

            component(componentId: string): ResolvedComponent {
                const found = components.find((c) => c.componentId === componentId);
                if (!found) {
                    throw new Error(
                        `component ${componentId} is not part of ${subject.representationId}`,
                    );
                }
                return found;
            },

            byRole(slot: string): ResolvedComponent[] {
                // A caller asking for "the audio tracks" should not have to know
                // which discriminators the producer chose, so audio.dialogue and
                // audio.music both answer byRole("audio").
                return components.filter(
                    (c) => c.role === slot || c.role.startsWith(`${slot}.`),
                );
            },

            async url(componentId?: string): Promise<string | null> {
                if (!signed) {
                    const fresh = await self.postResolve(
                        assetId,
                        accepts,
                        componentsMode,
                        opts,
                        true,
                    );
                    const freshComponents = Array.isArray(fresh.components)
                        ? (fresh.components as Array<Record<string, unknown>>)
                        : [];
                    for (const raw of freshComponents) {
                        // Same wire shape as the first resolve: snake_case component
                        // keys, location fields nested. Matching on `raw.componentId`
                        // found nothing, so `signed` flipped to true having copied no
                        // signed URL and `url()` silently fell back to the unsigned
                        // `uri` — a caller that asked for a signed URL got one that
                        // was not signed, with nothing logged.
                        const rawLocation =
                            (raw.location as Record<string, unknown> | undefined) ?? {};
                        const target = components.find(
                            (c) => c.componentId === String(raw.component_id ?? ""),
                        );
                        if (target) {
                            target.signedUrl =
                                (rawLocation.signed_url as string | undefined) ?? null;
                            target.delivery =
                                (rawLocation.delivery as string | undefined) ?? target.delivery;
                        }
                    }
                    signed = true;
                }
                const target = componentId
                    ? subject.component(componentId)
                    : subject.primary();
                return target.signedUrl ?? target.uri ?? null;
            },
        };

        return subject;
    }

    /**
     * One resolve round trip, mapping every refusal onto its own error class.
     *
     * Split out because signing is lazy: the same call is made twice, once for the
     * unsigned inventory and once when a URL is first asked for.
     */
    /**
     * `constraints` plus the run's `sourcePin` for the run's subject asset. Not added
     * when the caller asks for an exact generation or passes its own pin.
     */
    private withRunPin(
        assetId: string,
        constraints: Record<string, unknown> | undefined,
    ): Record<string, unknown> | undefined {
        const pin = this.sourcePin;
        if (!pin?.versionId || assetId !== this.sourcePinAssetId) return constraints;
        if (constraints?.representationVersionId || constraints?.sourcePin) return constraints;
        return { ...(constraints ?? {}), sourcePin: { ...pin } };
    }

    private async postResolve(
        assetId: string,
        accepts: string[],
        componentsMode: "primary" | "all",
        opts: ResolveSubjectOptions,
        sign: boolean,
    ): Promise<Record<string, unknown>> {
        const url = `${this.baseUrl}/v1/assets/${assetId}/resolve`;
        const body: Record<string, unknown> = { accepts, components: componentsMode, sign };
        const constraints = this.withRunPin(assetId, opts.constraints);
        if (constraints !== undefined) body.constraints = constraints;
        if (opts.region !== undefined) body.region = opts.region;

        const resp = await this.request("POST", url, body);

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }

        if (resp.status !== 200) {
            const error = (parsed.error as Record<string, unknown> | undefined) ?? {};
            const reason = String(error.reason ?? error.code ?? `HTTP ${resp.status}`);
            const detail =
                `asset ${assetId}, accepts=[${accepts.join(", ") || "<any>"}]: ${reason}`;
            if (resp.status >= 500) {
                throw new SubjectServiceError(
                    `${detail} (HTTP ${resp.status}) — the subject's availability is unknown, not absent`,
                    assetId,
                    accepts,
                    resp.status,
                );
            }
            if (resp.status === 403) throw new SubjectDenied(detail, assetId, accepts);
            if (reason === "in_glacier" || reason === "archived") {
                throw new SubjectArchived(detail, assetId, accepts);
            }
            if (reason === "ambiguous") throw new SubjectAmbiguous(detail, assetId, accepts);
            throw new SubjectUnresolved(detail, assetId, accepts);
        }

        const data = (parsed.data as Record<string, unknown> | null | undefined) ?? {};
        const decision = String(data.decision ?? "resolved");
        if (decision !== "resolved") {
            const detail =
                `asset ${assetId}, accepts=[${accepts.join(", ") || "<any>"}]: ${decision}`;
            if (decision === "archived") throw new SubjectArchived(detail, assetId, accepts);
            if (decision === "ambiguous") throw new SubjectAmbiguous(detail, assetId, accepts);
            if (decision === "denied") throw new SubjectDenied(detail, assetId, accepts);
            throw new SubjectUnresolved(detail, assetId, accepts);
        }
        return data;
    }

    /**
     * Register a new representation produced by a derive node.
     *
     * Calls POST /v1/assets/{assetId}/representations.
     * Returns the data envelope with assetId, representationId, purposes, version.
     */
    async registerRepresentation(
        assetId: string,
        opts: RegisterRepresentationOptions,
    ): Promise<Record<string, unknown>> {
        this.assertConfigured();

        const url = `${this.baseUrl}/v1/assets/${assetId}/representations`;

        // The Asset Service request model uses camelCase field names.
        const body: Record<string, unknown> = {
            purposes: opts.purposes,
            structure: opts.structure,
            technical: opts.technical,
            components: opts.components,
        };
        if (opts.derivedFrom !== undefined) {
            const derived: Record<string, unknown> = { ...opts.derivedFrom };
            const named = derived.representationId;
            if (this.sourcePin && derived.versionId == null && named === this.sourcePin.representationId) {
                derived.versionId = this.sourcePin.versionId;
            }
            body.derivedFrom = derived;
        }
        if (opts.producedBy !== undefined) body.producedBy = opts.producedBy;

        const resp = await this.request("POST", url, body);

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }

        // Unwrap the {"data": {...}} envelope; return the data record.
        return (parsed.data as Record<string, unknown> | undefined) ?? parsed;
    }

    /**
     * Update metadata for an asset under a specific namespace (schema-scoped).
     *
     * Calls PATCH /v1/assets/{assetId}/metadata with body { [namespace]: metadata }.
     *
     * Lineage-blind: this is the USER-patch shape — no `createdByRunId`, no
     * `generatedBy` — so the version is attributed to the node's service
     * principal with no run, pipeline or prompt. Pipeline writes belong in
     * `MetadataWriteClient` (./metadata_write.ts), which stamps both. Kept for
     * existing callers; do not add new ones.
     * HTTP 422 → throws MetadataValidationError with validationErrors from the response.
     * HTTP 200 → unwraps data; returns { assetId, complianceStatus, validationErrors }.
     */
    async updateMetadata(
        assetId: string,
        opts: { namespace: string; metadata: Record<string, unknown> },
    ): Promise<{ assetId: string; complianceStatus: string | null; validationErrors: unknown[] }> {
        this.assertConfigured();

        const url = `${this.baseUrl}/v1/assets/${assetId}/metadata`;
        const body: Record<string, unknown> = { [opts.namespace]: opts.metadata };

        const resp = await this.request("PATCH", url, body);

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }

        // HTTP 422: schema validation failed.
        if (resp.status === 422) {
            const error = (parsed.error as { message?: string; validationErrors?: unknown[] } | undefined) ?? {};
            throw new MetadataValidationError(
                error.message ?? "metadata validation failed",
                error.validationErrors ?? [],
            );
        }

        // Any other non-2xx is a hard failure — surface it instead of
        // fabricating a success envelope from an error body.
        if (!resp.ok) {
            const error = (parsed.error as { message?: string } | undefined) ?? {};
            throw new Error(
                `Asset metadata update failed for ${assetId} with status ${resp.status}` +
                (error.message ? `: ${error.message}` : ""),
            );
        }

        // On success (2xx), unwrap the {"data": {...}} envelope.
        const data = (parsed.data as Record<string, unknown> | undefined) ?? {};
        return {
            assetId: (data.assetId as string | undefined) ?? assetId,
            complianceStatus: (data.complianceStatus as string | null | undefined) ?? null,
            validationErrors: (data.validationErrors as unknown[] | undefined) ?? [],
        };
    }

    /**
     * Find the first representation for an asset that serves a given purpose.
     *
     * Calls GET /v1/assets/{assetId} and searches data.representations for the
     * first entry whose `purposes` array includes opts.purpose.
     * Returns the representationId or null if none matches.
     */
    async findRepresentation(
        assetId: string,
        opts: { purpose: string },
    ): Promise<string | null> {
        this.assertConfigured();

        const url = `${this.baseUrl}/v1/assets/${assetId}`;
        const resp = await this.request("GET", url);

        // A non-2xx GET (404/500/...) is a lookup failure, not "no matching
        // representation".  Surface it so retry/error handling kicks in rather
        // than masking it as a null result.
        if (!resp.ok) {
            throw new Error(
                `Asset lookup failed for ${assetId} with status ${resp.status}`,
            );
        }

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }

        const data = (parsed.data as Record<string, unknown> | undefined) ?? {};
        const representations = (data.representations as Array<Record<string, unknown>> | undefined) ?? [];

        const match = representations.find((rep) => {
            const purposes = (rep.purposes as string[] | undefined) ?? [];
            return purposes.includes(opts.purpose);
        });

        return (match?.representationId as string | undefined) ?? null;
    }

    /**
     * Promote or reclassify an existing representation (zero-copy).
     *
     * Calls PATCH /v1/assets/{assetId}/representations/{representationId}.
     * HTTP 422 → throws PurposeForbidden.
     * Any other non-2xx → throws an Error carrying `status`.
     * HTTP 2xx → returns data envelope with assetId, representationId, purposes, version, technicalChanged.
     */
    async reclassifyRepresentation(
        opts: ReclassifyRepresentationOptions,
    ): Promise<Record<string, unknown>> {
        this.assertConfigured();

        const { assetId, representationId } = opts;
        const url = `${this.baseUrl}/v1/assets/${assetId}/representations/${representationId}`;

        // addPurposes is always present; optional fields only included when provided.
        const body: Record<string, unknown> = { addPurposes: opts.addPurposes };
        if (opts.removePurposes !== undefined) body.removePurposes = opts.removePurposes;
        if (opts.technical !== undefined) body.technical = opts.technical;
        if (opts.status !== undefined) body.status = opts.status;

        const resp = await this.request("PATCH", url, body);

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }

        // HTTP 422: purpose invariant guard (e.g. can't add "master" to source_original).
        if (resp.status === 422) {
            const error = (parsed.error as { message?: string } | undefined) ?? {};
            throw new PurposeForbidden(error.message ?? "purpose forbidden");
        }

        // Any other non-2xx (404, 409, 5xx, API Gateway's 502 "Internal server
        // error", ...) is a hard failure. Surface it instead of returning the
        // error body as if it were a success envelope with no version.
        if (!resp.ok) {
            const error = (parsed.error as { message?: string } | undefined) ?? {};
            const detail = error.message ?? (parsed.message as string | undefined);
            throw Object.assign(
                new Error(
                    `Representation reclassification failed for ${assetId}/${representationId} ` +
                    `with status ${resp.status}` + (detail ? `: ${detail}` : ""),
                ),
                { status: resp.status },
            );
        }

        // On success (2xx), unwrap the {"data": {...}} envelope.
        return (parsed.data as Record<string, unknown> | undefined) ?? parsed;
    }

    // ---------------------------------------------------------------------------
    // Private helpers
    // ---------------------------------------------------------------------------

    /** Whether an Asset Service URL is configured. */
    get configured(): boolean {
        return Boolean(this.baseUrl);
    }

    /**
     * POST /v1/assets/resolve — the batch resolve `{{assets.*}}` preflight uses.
     * Returns the parsed body; a 5xx throws `SubjectServiceError` (transient), any
     * other non-2xx a plain error carrying `status` for the classifier.
     */
    async batchResolve(body: Record<string, unknown>): Promise<unknown> {
        this.assertConfigured();
        const resp = await this.request("POST", `${this.baseUrl}/v1/assets/resolve`, body);
        if (resp.status >= 500) {
            throw new SubjectServiceError(
                `asset service failed a batch resolve (HTTP ${resp.status})`,
                "",
                (body.accepts as string[] | undefined) ?? [],
                resp.status,
            );
        }
        if (resp.status < 200 || resp.status >= 300) {
            const text = await resp.text().catch(() => "");
            throw Object.assign(
                new Error(`asset service refused a batch resolve (HTTP ${resp.status}): ${text.slice(0, 500)}`),
                { status: resp.status },
            );
        }
        return resp.json();
    }

    private assertConfigured(): void {
        if (!this.baseUrl) {
            throw new Error(
                "AssetAccessor requires an assetServiceUrl; " +
                "pass one via assetServiceUrl= or set the ASSET_SERVICE_URL environment variable.",
            );
        }
    }

    private async request(
        method: string,
        url: string,
        body?: Record<string, unknown>,
    ): Promise<Response> {
        const headers: Record<string, string> = {
            "Content-Type": "application/json",
            "X-Tenant-Id": this.tenantId,
            "X-Correlation-Id": this.correlationId,
        };

        const init: RequestInit = { method, headers };
        if (body !== undefined) {
            init.body = JSON.stringify(body);
        }

        return signedFetch(url, init, {
            fetchFn: this.fetchFn,
            service: "execute-api",
        });
    }
}
