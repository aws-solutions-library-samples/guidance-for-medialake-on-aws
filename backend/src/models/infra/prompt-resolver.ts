/**
 * Infrastructure adapter for the Prompt Service — compiles a prompt reference
 * into the provider-agnostic intermediate representation.
 *
 * This is the ONLY place the Models Service talks to the Prompt Service, and the
 * only thing it asks for is a `CompileResult`. It returns the WHOLE result: the
 * `needs`, output, settings and segmentation block are what the fit check and the
 * translator run on.
 *
 * Authenticated with IAM SigV4 as `models-api`. When the call started with a person
 * (playground, chat Run) their identity travels as `X-On-Behalf-Of-User` and
 * `-Permissions`, both inside the signature, so the Prompts service checks THEIR
 * permission: a draft compile needs edit permission, and a Prompt Run is authorized
 * on `prompts:execute` without `models:invoke`.
 *
 */

import { HttpRequest } from '@smithy/protocol-http';
import type { PromptRef, RequestContext } from '../domain/models.js';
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
 * Error thrown when the Prompt Service rejects the supplied variables or the
 * reference. `details` carries the service's structured payload verbatim (the
 * offending variable, its constraint) so a caller sees WHICH one failed.
 */
export class PromptVariableError extends Error {
    public readonly code = 'PROMPT_VARIABLE_ERROR';
    public readonly statusCode: number;
    public readonly promptErrorCode: string | undefined;
    public readonly details: Record<string, unknown>;

    constructor(
        message: string,
        promptErrorCode?: string,
        details: Record<string, unknown> = {},
        statusCode = 400,
    ) {
        super(message);
        this.name = 'PromptVariableError';
        this.promptErrorCode = promptErrorCode;
        this.details = details;
        this.statusCode = statusCode;
    }
}

/** Kept for callers that import the former name. */
export const PromptSlotError = PromptVariableError;

interface CompileEnvelope {
    data?: Partial<CompileResult>;
}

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
 * API Gateway's integration timeout is 29 s; the extra second lets the gateway's
 * own 504 through so the error names the real failure rather than this guard.
 */
const COMPILE_TIMEOUT_MS = 30_000;


/** A human-readable label of the reference, for error messages. */
export function describePromptRef(promptRef: PromptRef): string {
    if (promptRef.inline) return 'inline';
    const ref = promptRef.promptRef;
    if (!ref) return 'unknown';
    if (ref.draft) return `${ref.promptId}@draft`;
    return `${ref.promptId}@${ref.version ?? ref.label ?? ref.range ?? 'latest'}`;
}

/** The compile request body the Prompts API takes. */
export function compileRequestBody(promptRef: PromptRef): Record<string, unknown> {
    if (promptRef.inline) {
        return { inline: promptRef.inline, variables: promptRef.variables ?? {} };
    }
    const ref = promptRef.promptRef!;
    return {
        ...(ref.version ? { version: ref.version } : {}),
        ...(ref.label ? { label: ref.label } : {}),
        ...(ref.range ? { range: ref.range } : {}),
        ...(ref.draft ? { draft: true } : {}),
        variables: promptRef.variables ?? {},
    };
}

/**
 * Compile a prompt reference into its intermediate representation.
 *
 * @param promptRef - the prompt to compile, with its variable values
 * @param ctx - the invocation's tenant and, when a person made the call, who
 * @throws {PromptNotFoundError} the prompt, label or range does not exist (404)
 * @throws {PromptVariableError} variable validation or a prompt-side gate failed (400/422)
 */
export async function resolvePrompt(
    promptRef: PromptRef,
    ctx: string | Pick<RequestContext, 'tenantId' | 'onBehalfOf'> | undefined,
): Promise<CompileResult> {
    const tenantId = typeof ctx === 'string' ? ctx : ctx?.tenantId;
    const onBehalfOf = typeof ctx === 'string' ? undefined : ctx?.onBehalfOf;
    const promptId = promptRef.inline ? 'inline' : promptRef.promptRef!.promptId;
    const refLabel = describePromptRef(promptRef);
    // `||` so CI's empty-string AWS_REGION falls back too (see integration-client).
    const region = process.env.AWS_REGION || 'us-east-1';

    const url = new URL(serviceUrl(ServicePaths.PROMPTS, `${encodeURIComponent(promptId)}/compile`));
    const body = JSON.stringify(compileRequestBody(promptRef));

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
            // caller's tenant rather than the service principal's `system` fallback.
            ...(tenantId ? { 'X-Tenant-ID': tenantId } : {}),
            // The person behind the call. The authorizer intersects the
            // models-api ceiling with these permissions; a draft compile without a
            // person is refused by the Prompts service.
            ...(onBehalfOf?.userId
                ? {
                      'X-On-Behalf-Of-User': onBehalfOf.userId,
                      ...(onBehalfOf.permissions.length
                          ? { 'X-On-Behalf-Of-Permissions': onBehalfOf.permissions.join(',') }
                          : {}),
                  }
                : {}),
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
        const reason =
            error instanceof Error && error.name === 'TimeoutError'
                ? `no response within ${COMPILE_TIMEOUT_MS} ms`
                : error instanceof Error
                  ? error.message
                  : String(error);
        throw new Error(`Prompt Service compile of '${refLabel}' failed: ${reason}`);
    }

    if (!response.ok) {
        await handlePromptServiceError(response, promptId, refLabel);
    }

    const parsed = (await response.json()) as CompileEnvelope;
    if (!parsed.data || typeof parsed.data !== 'object') {
        throw new Error(`Prompt Service compile of '${refLabel}' returned no \`data\` envelope`);
    }
    return normalizeCompileResult(parsed.data);
}

async function handlePromptServiceError(response: Response, promptId: string, ref: string): Promise<never> {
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
    if (response.status === 422 || response.status === 400 || response.status === 409) {
        throw new PromptVariableError(
            error.message ?? 'Prompt variable validation failed',
            error.code,
            error.details ?? {},
            response.status === 409 ? 409 : 400,
        );
    }
    if (response.status === 401 || response.status === 403) {
        throw new PromptVariableError(
            error.message ?? 'The Prompt Service refused this caller',
            error.code,
            error.details ?? {},
            403,
        );
    }
    throw new Error(
        `Prompt Service error compiling '${promptId}' (${ref}): ${response.status} ${response.statusText} — ${error.message ?? 'Unknown error'}`,
    );
}

/**
 * Everything that follows a model alias, from the Prompt Service: the prompts
 * whose latest version recommends it and the pipeline bindings whose node runs on it.
 * A signed `GET /prompts/followers?alias=…`; the Models service fit-checks each of
 * them when the alias is re-pointed.
 */
export interface AliasFollowers {
    prompts: { promptId: string; slug?: string; name?: string; version?: string | null; owner?: string }[];
    bindings: {
        promptId: string;
        pipelineId: string;
        nodeId: string;
        pipelineName?: string;
        range?: string | null;
        label?: string | null;
        version?: string | null;
    }[];
}

export async function fetchAliasFollowers(aliasId: string, tenantId: string): Promise<AliasFollowers> {
    const region = process.env.AWS_REGION || 'us-east-1';
    const url = new URL(serviceUrl(ServicePaths.PROMPTS, 'followers'));
    url.searchParams.set('alias', aliasId);
    const request = new HttpRequest({
        method: 'GET',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        query: Object.fromEntries(url.searchParams),
        headers: {
            host: url.hostname,
            'X-Source-Service': 'models-api',
            'X-Tenant-ID': tenantId,
        },
    });
    const signed = await signPlatformRequest(request, region);
    const response = await fetch(url.toString(), {
        method: 'GET',
        headers: signed.headers as Record<string, string>,
        signal: AbortSignal.timeout(COMPILE_TIMEOUT_MS),
    });
    if (!response.ok) {
        throw new Error(`Prompt Service followers of '${aliasId}' failed: HTTP ${response.status}`);
    }
    const parsed = (await response.json()) as { data?: Partial<AliasFollowers> };
    return { prompts: parsed.data?.prompts ?? [], bindings: parsed.data?.bindings ?? [] };
}
