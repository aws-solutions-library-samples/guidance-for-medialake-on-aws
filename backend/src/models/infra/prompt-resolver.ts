/**
 * Infrastructure adapter for the Prompt Service — compiles a prompt reference
 * into the provider-agnostic intermediate representation.
 *
 * This is the ONLY place the Models Service talks to the Prompt Service, and the
 * only thing it asks for is a `CompileResult`. It deliberately returns the WHOLE
 * result rather than just the messages: the capability requirements, output
 * contract, tool definitions, awaiting bindings, and entity anchors are what the
 * gates and the translator run on, and discarding them here is what made v1
 * silently flatten structured prompts into a single string.
 *
 * Authenticated with IAM SigV4.
 *
 */

import { HttpRequest } from '@smithy/protocol-http';
import type { PromptRef } from '../domain/models.js';
import { normalizeCompileResult, type CompileResult } from '../domain/prompt-ir.js';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';

/**
 * Error thrown when a prompt is not found in the Prompt Service.
 * Maps to HTTP 400 `PROMPT_NOT_FOUND`.
 */
export class PromptNotFoundError extends Error {
    public readonly code = 'PROMPT_NOT_FOUND';
    public readonly statusCode = 400;

    constructor(promptId: string, ref: string) {
        super(`Prompt not found: ${promptId}@${ref}`);
        this.name = 'PromptNotFoundError';
    }
}

/**
 * Error thrown when the Prompt Service rejects the supplied slots.
 *
 * `details` carries the service's structured payload verbatim (the offending
 * slot name, its constraint, the PII policy that rejected it) so a caller sees
 * WHICH slot failed rather than just that one did.
 */
export class PromptSlotError extends Error {
    public readonly code = 'PROMPT_SLOT_ERROR';
    public readonly statusCode = 400;
    public readonly promptErrorCode: string | undefined;
    public readonly details: Record<string, unknown>;

    constructor(message: string, promptErrorCode?: string, details: Record<string, unknown> = {}) {
        super(message);
        this.name = 'PromptSlotError';
        this.promptErrorCode = promptErrorCode;
        this.details = details;
    }
}

/**
 * The `{ data, meta }` envelope every Prompt Service success body carries
 * (`shared_utilities.json_response`). `data` is the compile result; `Partial`
 * because `exclude_none=True` omits absent optional fields rather than nulling
 * them.
 */
interface CompileEnvelope {
    data?: Partial<CompileResult>;
}

/** The `{ error: { code, message, field, details }, meta }` failure envelope. */
interface ErrorEnvelope {
    error?: {
        code?: string;
        message?: string;
        field?: string;
        details?: Record<string, unknown>;
    };
}

/**
 * How long one compile call may take before the invocation gives up on it.
 *
 * API Gateway's integration timeout is 29 s, so nothing useful arrives after
 * that; the extra second lets the gateway's own 504 through so the error names
 * the real failure rather than this guard.
 */
const COMPILE_TIMEOUT_MS = 30_000;


/**
 * Compile a prompt reference into its intermediate representation.
 *
 * The request body is the v2 compile contract: `slots` (render-time values),
 * plus an optional `alias`/`version` pin and raw `history`. Template variables
 * are deliberately NOT sendable — they are frozen into the stored version at
 * import time, so the Prompt Service does not accept them here and a caller
 * cannot change a template's structure at invoke time.
 *
 * @param promptRef - the prompt to compile, with its slot values
 * @param tenantId - the INVOCATION's tenant, forwarded so lookup is tenant-scoped
 * @returns the full compile result, normalized so every field is present
 * @throws {PromptNotFoundError} the prompt or its alias does not exist (404)
 * @throws {PromptSlotError} slot validation or a prompt-side gate failed (400/422)
 */
export async function resolvePrompt(
    promptRef: PromptRef,
    tenantId?: string,
): Promise<CompileResult> {
    const { promptId, alias, version } = promptRef.promptRef;
    // `||` so CI's empty-string AWS_REGION falls back too (see integration-client).
    const region = process.env.AWS_REGION || 'us-east-1';

    const url = new URL(
        serviceUrl(ServicePaths.PROMPTS, `${encodeURIComponent(promptId)}/compile`),
    );
    // Omit `alias`/`version` when unset rather than sending null: the Prompt
    // Service treats an absent pin as "the current published version", which is
    // the intended default, and an explicit null would fail its XOR validation.
    const body = JSON.stringify({
        ...(alias ? { alias } : {}),
        ...(version !== undefined ? { version } : {}),
        slots: promptRef.slots ?? {},
        ...(promptRef.history?.length ? { history: promptRef.history } : {}),
    });

    const request = new HttpRequest({
        method: 'POST',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        query: Object.fromEntries(url.searchParams),
        headers: {
            'Content-Type': 'application/json',
            host: url.hostname,
            // The service id this call acts as. The authorizer identifies the
            // caller from the signed identity proof (signPlatformRequest) and
            // accepts this id only because the Lambda's role is bound to it.
            // Set before signing so it's covered by the SigV4 signature.
            'X-Source-Service': 'models-api',
            // Forward the INVOCATION's tenant so the prompt is looked up under the
            // caller's tenant. A service principal otherwise resolves to tenant
            // "system" at the authorizer, and the compile would 404 ("Prompt not
            // found") because the prompt lives under the invoking tenant.
            ...(tenantId ? { 'X-Tenant-ID': tenantId } : {}),
        },
        body,
    });

    const signedRequest = await signPlatformRequest(request, region);

    let response: Response;
    try {
        response = await fetch(url.toString(), {
            method: 'POST',
            headers: signedRequest.headers as Record<string, string>,
            body,
            signal: AbortSignal.timeout(COMPILE_TIMEOUT_MS),
        });
    } catch (error) {
        // Without this, a hung compile held the invocation until the worker's own
        // deadline, and a transport failure surfaced as a bare fetch error with no
        // prompt named in it.
        const reason =
            error instanceof Error && error.name === 'TimeoutError'
                ? `no response within ${COMPILE_TIMEOUT_MS} ms`
                : error instanceof Error
                  ? error.message
                  : String(error);
        throw new Error(
            `Prompt Service compile of '${promptId}' (${alias ?? String(version ?? 'current')}) failed: ${reason}`,
        );
    }

    if (!response.ok) {
        await handlePromptServiceError(response, promptId, alias ?? String(version ?? 'current'));
    }

    // The Prompt Service answers with the `{ data, meta }` envelope only.
    const parsed = (await response.json()) as CompileEnvelope;
    if (!parsed.data || typeof parsed.data !== 'object') {
        throw new Error(
            `Prompt Service compile of '${promptId}' (${alias ?? String(version ?? 'current')}) ` +
                'returned no `data` envelope',
        );
    }
    return normalizeCompileResult(parsed.data);
}

/**
 * Map Prompt Service HTTP errors to domain errors.
 *
 * The message and details are read from `body.error`, which is where
 * `shared_utilities` puts them — reading them from the top level (as v1 did)
 * always missed, so every prompt-side failure surfaced as the generic fallback
 * text and the actual reason was lost.
 */
async function handlePromptServiceError(
    response: Response,
    promptId: string,
    ref: string,
): Promise<never> {
    let envelope: ErrorEnvelope = {};
    try {
        envelope = (await response.json()) as ErrorEnvelope;
    } catch {
        // Response body may not be JSON (gateway-level failures).
    }
    const error = envelope.error ?? {};

    if (response.status === 404) {
        throw new PromptNotFoundError(promptId, ref);
    }

    if (response.status === 422 || response.status === 400) {
        throw new PromptSlotError(
            error.message ?? 'Prompt slot validation failed',
            error.code,
            error.details ?? {},
        );
    }

    throw new Error(
        `Prompt Service error compiling '${promptId}' (${ref}): ${response.status} ${response.statusText} — ${error.message ?? 'Unknown error'}`,
    );
}
