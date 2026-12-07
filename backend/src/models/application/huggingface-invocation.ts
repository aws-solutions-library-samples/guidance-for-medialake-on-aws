/**
 * Calling a Hugging Face catalog row.
 *
 * `huggingFaceCall` runs the invoke-time checks every call makes, fail-closed, and resolves
 * what the transport needs. The queued media adapter and the transcription adapter
 * both start here, so the checks cannot differ by task.
 */

import { getProvider, getProviderModel } from '../infra/catalog-repository.js';
import { resolveProviderCredentials } from '../infra/integration-client.js';
import { DEFAULT_HUGGINGFACE_CONFIG, HF_TOKEN_EXACT, type HuggingFaceProviderConfig } from '../domain/huggingface.js';
import { HUGGINGFACE_CATALOG, postureAllowsByDefault, postureOf } from '../domain/huggingface-catalog.js';
import type { HuggingFaceRowSpec, ResolvedModel } from '../domain/models.js';
import { MediaGenerationError } from '../infra/fal-media-adapter.js';
import {
    HuggingFaceRouterError,
    type RouterCredentials,
} from '../infra/huggingface-transport.js';
import { artifactHostsFor } from '../infra/provider-artifact-hosts.js';
import type { HostRule } from '../infra/safe-fetch.js';

/**
 * A Hugging Face failure, classified by `error-outcome.ts` with the Hugging Face error table:
 * a 403 is an auth failure here (not a billing state as for fal), and an accepted
 * request that cannot be finished is `PROVIDER_INCOMPLETE_RESPONSE`, never retried.
 */
export class HuggingFaceMediaError extends MediaGenerationError {
    constructor(
        message: string,
        readonly hfCode:
            | 'PROVIDER_AUTH_FAILED'
            | 'PROVIDER_BILLING_REQUIRED'
            | 'PROVIDER_REJECTED_REQUEST'
            | 'PROVIDER_RATE_LIMITED'
            | 'PROVIDER_UNAVAILABLE'
            | 'PROVIDER_INCOMPLETE_RESPONSE'
            | 'GENERATION_FAILED'
            | 'PROVIDER_NOT_ALLOWED',
        opts: { statusCode?: number; retryable?: boolean; throttled?: boolean } = {},
    ) {
        super(message, opts);
        this.name = 'HuggingFaceMediaError';
    }
}

/** Map a transport error to its Hugging Face error code, keeping only the redacted reason. */
export function toHuggingFaceMediaError(error: unknown): HuggingFaceMediaError {
    if (error instanceof HuggingFaceMediaError) return error;
    if (!(error instanceof HuggingFaceRouterError)) {
        const message = error instanceof Error ? error.message : String(error);
        return new HuggingFaceMediaError(`Hugging Face call failed: ${message}`, 'PROVIDER_UNAVAILABLE', {
            retryable: true,
        });
    }
    const reason = error.safeReason;
    if (error.accepted) {
        return error.status === null
            ? new HuggingFaceMediaError(`Hugging Face accepted the request but ${reason}`, 'PROVIDER_INCOMPLETE_RESPONSE')
            : new HuggingFaceMediaError(`Hugging Face downstream failed: ${reason}`, 'GENERATION_FAILED', {
                  statusCode: error.status,
              });
    }
    const status = error.status;
    if (status === null || status >= 500) {
        return new HuggingFaceMediaError(`Hugging Face is unavailable: ${reason}`, 'PROVIDER_UNAVAILABLE', {
            statusCode: status ?? undefined,
            retryable: true,
        });
    }
    if (status === 401 || status === 403) {
        return new HuggingFaceMediaError(`Hugging Face refused the token (${status}): ${reason}`, 'PROVIDER_AUTH_FAILED', {
            statusCode: status,
        });
    }
    if (status === 402) {
        return new HuggingFaceMediaError(`Hugging Face billing is required: ${reason}`, 'PROVIDER_BILLING_REQUIRED', {
            statusCode: status,
        });
    }
    if (status === 429) {
        return new HuggingFaceMediaError(`Hugging Face rate limit: ${reason}`, 'PROVIDER_RATE_LIMITED', {
            statusCode: status,
            throttled: true,
        });
    }
    return new HuggingFaceMediaError(`Hugging Face rejected the request (${status}): ${reason}`, 'PROVIDER_REJECTED_REQUEST', {
        statusCode: status,
    });
}

export interface HuggingFaceCall {
    spec: HuggingFaceRowSpec;
    creds: RouterCredentials;
    /** Hosts outputs may be downloaded from, with no credentials. */
    artifactHosts: readonly HostRule[];
}

function notAllowed(message: string): HuggingFaceMediaError {
    return new HuggingFaceMediaError(message, 'PROVIDER_NOT_ALLOWED');
}

/**
 * The invoke-time checks, then the credentials.
 *
 * The provider record is re-read on every call, so a downstream or model removed from
 * the allowlist, or a posture acceptance withdrawn, refuses the very next call. A
 * missing provider, setting or token is a refusal, never a pass.
 */
export async function huggingFaceCall(
    model: Pick<ResolvedModel, 'tenantId' | 'providerModelId' | 'huggingface'>,
    deps: {
        loadProvider?: typeof getProvider;
        loadRow?: typeof getProviderModel;
        resolveToken?: (credentialRef: string, tenantId: string) => Promise<string | undefined>;
    } = {},
): Promise<HuggingFaceCall> {
    // A job payload carries only the row id; the pinned pair is read from the catalog row,
    // which must still be active (a row removed by sync is not callable).
    let spec = model.huggingface;
    if (!spec) {
        const row = await (deps.loadRow ?? getProviderModel)(model.tenantId, 'huggingface', model.providerModelId);
        if (row && row.status === 'active') spec = row.huggingface;
    }
    if (!spec) throw notAllowed(`${model.providerModelId} is not an active Hugging Face catalog row`);
    const provider = await (deps.loadProvider ?? getProvider)(model.tenantId, 'huggingface');
    if (!provider || provider.type !== 'huggingface' || provider.status !== 'active') {
        throw notAllowed('no active Hugging Face provider is configured');
    }
    const settings: HuggingFaceProviderConfig = { ...DEFAULT_HUGGINGFACE_CONFIG, ...(provider.config.huggingface ?? {}) };
    if (!settings.allowedDownstream.includes(spec.downstream)) {
        throw notAllowed(`downstream '${spec.downstream}' is no longer allowed on this provider`);
    }
    const shipped = HUGGINGFACE_CATALOG.remote.some((m) => m.repo === spec.repo);
    if (!shipped && !settings.allowedModels.includes(spec.repo)) {
        throw notAllowed(`model '${spec.repo}' is in neither the shipped catalog nor the provider's allowlist`);
    }
    if (!postureAllowsByDefault(spec.downstream)) {
        const stated = postureOf(spec.downstream)?.trainsOnInput ?? 'unknown';
        const accepted = settings.postureAcceptances?.[spec.downstream];
        if (!accepted || accepted.trainsOnInput !== stated) {
            throw notAllowed(`the data posture of '${spec.downstream}' (trainsOnInput: ${stated}) has not been accepted`);
        }
    }
    const token = await (deps.resolveToken ??
        (async (ref, tenant) => (await resolveProviderCredentials(ref, tenant)).credentials.apiKey))(
        provider.credentialRef,
        provider.tenantId,
    );
    if (!token || !HF_TOKEN_EXACT.test(token)) {
        throw new HuggingFaceMediaError('the Hugging Face provider has no usable token', 'PROVIDER_AUTH_FAILED');
    }
    return {
        spec,
        creds: { token, billingMode: settings.billingMode, ...(settings.billTo ? { billTo: settings.billTo } : {}) },
        artifactHosts: artifactHostsFor(`huggingface:${spec.downstream}`),
    };
}
