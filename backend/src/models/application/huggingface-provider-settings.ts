/**
 * The Hugging Face part of creating and updating a provider.
 *
 * Shared by `create-provider` and `update-provider` so both apply the same shape checks
 * and the same token check, and refuse in the same words.
 */

import {
    DEFAULT_HUGGINGFACE_CONFIG,
    huggingFaceSettingsIssues,
    type HuggingFaceProviderConfig,
    type SettingsIssue,
} from '../domain/huggingface.js';
import type { ProviderType } from '../domain/models.js';
import {
    HUGGINGFACE_CATALOG,
    postureAllowsByDefault,
    postureOf,
    recommendedDownstreams,
    type HuggingFaceCatalog,
} from '../domain/huggingface-catalog.js';
import { checkHuggingFaceToken, type TokenCheckDeps } from './huggingface-token-check.js';

export interface HuggingFaceSettingsPatch {
    allowedDownstream?: string[];
    allowedModels?: string[];
    billingMode?: 'personal' | 'organization';
    billTo?: string | null;
    /** Record an administrator's acceptance of these downstreams' posture. */
    acceptPosture?: string[];
    /** Withdraw an acceptance; a downstream that still needs one must leave the allowlist. */
    revokePosture?: string[];
    /**
     * "Use recommended": the recommendation version the administrator was shown. The
     * recommended downstreams are added to `allowedDownstream`; a version that
     * is no longer current is refused, so nobody accepts a set they did not see.
     */
    useRecommended?: number;
}

export type SettingsResult =
    | { ok: true; settings: HuggingFaceProviderConfig | undefined }
    | { ok: false; status: number; code: string; message: string; details?: SettingsIssue[] };

/** Merge a patch into the current settings (absent fields are kept; `billTo: null` clears). */
export function mergeHuggingFaceSettings(
    current: HuggingFaceProviderConfig | undefined,
    patch: HuggingFaceSettingsPatch | undefined,
    actor = 'unknown',
    now: Date = new Date(),
    catalog: HuggingFaceCatalog = HUGGINGFACE_CATALOG,
): HuggingFaceProviderConfig {
    const base: HuggingFaceProviderConfig = { ...DEFAULT_HUGGINGFACE_CONFIG, ...(current ?? {}) };
    if (!patch) return base;
    const merged: HuggingFaceProviderConfig = {
        ...base,
        ...(patch.allowedDownstream !== undefined ? { allowedDownstream: patch.allowedDownstream } : {}),
        ...(patch.allowedModels !== undefined ? { allowedModels: patch.allowedModels } : {}),
        ...(patch.billingMode !== undefined ? { billingMode: patch.billingMode } : {}),
    };
    if (patch.billTo === null) delete merged.billTo;
    else if (patch.billTo !== undefined) merged.billTo = patch.billTo;
    // Leaving organization mode drops the organization, rather than refusing the switch.
    if (merged.billingMode === 'personal' && patch.billingMode === 'personal') delete merged.billTo;
    if (patch.useRecommended !== undefined) {
        merged.allowedDownstream = [...new Set([...merged.allowedDownstream, ...recommendedDownstreams(catalog)])];
        merged.recommendationVersion = patch.useRecommended;
    }
    if (patch.acceptPosture?.length || patch.revokePosture?.length) {
        const acceptances = { ...(merged.postureAcceptances ?? {}) };
        for (const d of patch.revokePosture ?? []) delete acceptances[d];
        for (const d of patch.acceptPosture ?? []) {
            acceptances[d] = {
                acceptedBy: actor,
                acceptedAt: now.toISOString(),
                trainsOnInput: postureOf(d, catalog)?.trainsOnInput ?? 'unknown',
            };
        }
        merged.postureAcceptances = acceptances;
    }
    return merged;
}

/**
 * R13: every allowed downstream either has a `trainsOnInput: false` posture in the
 * catalog or a recorded acceptance of the posture it has now. An acceptance recorded for
 * a different posture (the catalog changed) no longer counts.
 */
export function postureIssues(
    settings: HuggingFaceProviderConfig,
    catalog: HuggingFaceCatalog = HUGGINGFACE_CATALOG,
): SettingsIssue[] {
    const issues: SettingsIssue[] = [];
    settings.allowedDownstream.forEach((d, i) => {
        if (postureAllowsByDefault(d, catalog)) return;
        const posture = postureOf(d, catalog);
        const stated = posture?.trainsOnInput ?? 'unknown';
        const accepted = settings.postureAcceptances?.[d];
        if (accepted && accepted.trainsOnInput === stated) return;
        issues.push({
            field: `allowedDownstream.${i}`,
            message: posture
                ? `${d} (${posture.company}) states trainsOnInput: ${stated}; accept its data posture ` +
                  'explicitly (acceptPosture) to allow it'
                : `${d} has no recorded data posture; accept it explicitly (acceptPosture) to allow it`,
        });
    });
    return issues;
}

/** The settings without the stored token check, as audited. */
export function auditedSettings(settings: HuggingFaceProviderConfig | undefined): Record<string, unknown> | null {
    if (!settings) return null;
    const { tokenCheck: _tokenCheck, ...rest } = settings;
    return rest;
}

/**
 * Validate, and when needed re-check the token for, a provider's Hugging Face settings.
 *
 * `needsTokenCheck` is true on create and whenever the credential or the billing fields
 * change: those are what the token check depends on. A Hub that cannot be reached
 * refuses the change (503) rather than saving settings nobody verified.
 */
export async function resolveHuggingFaceSettings(args: {
    type: ProviderType;
    tenantId: string;
    credentialRef: string;
    current: HuggingFaceProviderConfig | undefined;
    patch: HuggingFaceSettingsPatch | undefined;
    needsTokenCheck: boolean;
    deps?: TokenCheckDeps;
    actor?: string;
    now?: Date;
    catalog?: HuggingFaceCatalog;
}): Promise<SettingsResult> {
    if (args.type !== 'huggingface') {
        if (args.patch !== undefined) {
            return {
                ok: false,
                status: 422,
                code: 'VALIDATION_ERROR',
                message: `config.huggingface applies only to 'huggingface' providers, not '${args.type}'`,
            };
        }
        return { ok: true, settings: args.current };
    }
    const catalog = args.catalog ?? HUGGINGFACE_CATALOG;
    if (args.patch?.useRecommended !== undefined && args.patch.useRecommended !== catalog.recommendedDownstream.version) {
        return {
            ok: false,
            status: 409,
            code: 'RECOMMENDATION_CHANGED',
            message:
                `The recommendation is now version ${catalog.recommendedDownstream.version}, not ` +
                `${args.patch.useRecommended}; review it again before applying it.`,
        };
    }
    const settings = mergeHuggingFaceSettings(args.current, args.patch, args.actor, args.now, catalog);
    const issues = [...huggingFaceSettingsIssues(settings), ...postureIssues(settings, catalog)];
    if (issues.length > 0) {
        return { ok: false, status: 422, code: 'VALIDATION_ERROR', message: 'Invalid Hugging Face settings', details: issues };
    }
    if (!args.needsTokenCheck) return { ok: true, settings };
    const outcome = await checkHuggingFaceToken(args.credentialRef, args.tenantId, settings, args.deps);
    if (outcome.kind === 'unverified') {
        return {
            ok: false,
            status: 503,
            code: 'PROVIDER_UNAVAILABLE',
            message: `The Hugging Face token could not be verified: ${outcome.reason}. Nothing was saved.`,
        };
    }
    if (!outcome.check.ok) {
        return {
            ok: false,
            status: 422,
            code: 'PROVIDER_AUTH_FAILED',
            message: `The Hugging Face token was refused: ${outcome.check.reason}.`,
        };
    }
    return { ok: true, settings: { ...settings, tokenCheck: outcome.check } };
}

/** Whether a patch touches what the token check depends on. */
export function patchNeedsTokenCheck(patch: HuggingFaceSettingsPatch | undefined): boolean {
    return patch !== undefined && (patch.billingMode !== undefined || patch.billTo !== undefined);
}
