/**
 * Hugging Face provider settings and token checks.
 *
 * Pure: no I/O. The `whoami-v2` call itself lives in `infra/huggingface-hub.ts`; this
 * module decides what its answer means.
 *
 * Where the settings live. The billing mode is a property of "the HF
 * integration". The Integrations record is provider-neutral (a type, an auth method and
 * a secret), and the provider record is what every Hugging Face invocation re-reads
 * and what `ProviderUpdated` audits. So `allowedDownstream`,
 * `allowedModels`, `billingMode` and `billTo` are all kept on the provider's
 * `config.huggingface`; the integration holds only the token.
 */

/** The only host an HF token is ever sent to for inference. */
export const HF_ROUTER_HOST = 'router.huggingface.co';
/** The only other host it is sent to: the `whoami-v2` check. */
export const HF_HUB_HOST = 'huggingface.co';

/** `hf_` followed by 30 or more alphanumerics: enforced at save, and redacted. */
export const HF_TOKEN_PATTERN = /hf_[A-Za-z0-9]{30,}/;
export const HF_TOKEN_EXACT = /^hf_[A-Za-z0-9]{30,}$/;

/** The fine-grained permission named "Make calls to Inference Providers" on the Hub. */
export const HF_INFERENCE_PERMISSION = 'inference.serverless.write';

/** Downstream ids as the Hub spells them (`fal-ai`, `replicate`, `hf-inference`, …). */
const DOWNSTREAM_ID = /^[a-z0-9][a-z0-9-]{0,63}$/;
/**
 * A Hub repository id, `owner/name`. No `:` suffix: a provider or policy suffix such as
 * `:fastest` or `:cheapest` would let the router choose who processes the data.
 */
const HUB_MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}\/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/;
/** An HF organization name. */
const ORG_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/;
/** An Enterprise resource-group id: a 24-character hex object id. */
const RESOURCE_GROUP_ID = /^[0-9a-f]{24}$/;

export const MAX_ALLOWED_DOWNSTREAM = 16;
export const MAX_ALLOWED_MODELS = 200;

export type HuggingFaceBillingMode = 'personal' | 'organization';

/** The stored outcome of the last `whoami-v2` check. Never the token. */
export interface HuggingFaceTokenCheck {
    checkedAt: string;
    ok: boolean;
    /** `fineGrained`, `read` or `write` as the Hub reports the token's role. */
    tokenRole: string | null;
    inferencePermission: boolean;
    /** Organization mode with an org name: whether the token's user belongs to it. */
    orgMember: boolean | null;
    /** Why the check failed, in words safe to show an administrator. */
    reason: string | null;
}

export interface HuggingFaceProviderConfig {
    /** Downstreams that may appear in the catalog or be called. Empty by default. */
    allowedDownstream: string[];
    /** Hub model ids an administrator added beyond the shipped list. */
    allowedModels: string[];
    billingMode: HuggingFaceBillingMode;
    /** Organization name or resource-group id; present only in organization mode. */
    billTo?: string;
    tokenCheck?: HuggingFaceTokenCheck;
    /**
     * Downstreams whose posture is not `trainsOnInput: false` that an administrator
     * accepted anyway. Each records who accepted which posture, and when.
     */
    postureAcceptances?: Record<string, PostureAcceptance>;
    /** The `recommended_downstream.version` last applied with "Use recommended". */
    recommendationVersion?: number;
}

export interface PostureAcceptance {
    acceptedBy: string;
    acceptedAt: string;
    /** The posture as the catalog stated it when accepted. */
    trainsOnInput: 'true' | 'false' | 'unknown';
}

export const DEFAULT_HUGGINGFACE_CONFIG: Readonly<HuggingFaceProviderConfig> = Object.freeze({
    allowedDownstream: [],
    allowedModels: [],
    billingMode: 'personal',
});

export type BillToKind = 'organization' | 'resource-group';

/** What a `billTo` value names, or null when it is neither form. */
export function billToKind(billTo: string): BillToKind | null {
    if (RESOURCE_GROUP_ID.test(billTo)) return 'resource-group';
    if (ORG_NAME.test(billTo)) return 'organization';
    return null;
}

export interface SettingsIssue {
    field: string;
    message: string;
}

/** Shape checks on the settings an administrator writes. Empty when they are valid. */
export function huggingFaceSettingsIssues(config: HuggingFaceProviderConfig): SettingsIssue[] {
    const issues: SettingsIssue[] = [];
    const seen = new Set<string>();
    config.allowedDownstream.forEach((d, i) => {
        if (!DOWNSTREAM_ID.test(d)) {
            issues.push({ field: `allowedDownstream.${i}`, message: `'${d}' is not a downstream provider id` });
        } else if (seen.has(d)) {
            issues.push({ field: `allowedDownstream.${i}`, message: `'${d}' is listed twice` });
        }
        seen.add(d);
    });
    if (config.allowedDownstream.length > MAX_ALLOWED_DOWNSTREAM) {
        issues.push({ field: 'allowedDownstream', message: `at most ${MAX_ALLOWED_DOWNSTREAM} downstreams` });
    }
    const models = new Set<string>();
    config.allowedModels.forEach((m, i) => {
        if (!HUB_MODEL_ID.test(m)) {
            issues.push({
                field: `allowedModels.${i}`,
                message: `'${m}' is not a Hub model id (owner/name, with no ':' suffix)`,
            });
        } else if (models.has(m)) {
            issues.push({ field: `allowedModels.${i}`, message: `'${m}' is listed twice` });
        }
        models.add(m);
    });
    if (config.allowedModels.length > MAX_ALLOWED_MODELS) {
        issues.push({ field: 'allowedModels', message: `at most ${MAX_ALLOWED_MODELS} models` });
    }
    if (config.billingMode === 'organization') {
        if (!config.billTo) {
            issues.push({ field: 'billTo', message: 'organization billing needs an organization or resource group' });
        } else if (billToKind(config.billTo) === null) {
            issues.push({
                field: 'billTo',
                message: 'must be an HF organization name or a 24-character resource-group id',
            });
        }
    } else if (config.billTo) {
        issues.push({ field: 'billTo', message: 'billTo is set only in organization billing mode' });
    }
    return issues;
}

/** The parts of a `whoami-v2` answer this check reads. */
export interface WhoAmI {
    name?: string;
    orgs?: Array<{ name?: string }>;
    auth?: {
        accessToken?: {
            role?: string;
            fineGrained?: {
                global?: string[];
                scoped?: Array<{ entity?: { type?: string; name?: string }; permissions?: string[] }>;
            } | null;
        };
    };
}

/**
 * Decide whether a token suits this provider's settings.
 *
 * - The token must be fine-grained: a classic `write` token can also push to every
 *   repository its user can write, which an inference integration has no need for.
 * - It needs the Inference Providers permission: globally; in personal mode, scoped to the
 *   token's own user (where the Hub puts it); or, in organization mode with an org name,
 *   scoped to that organization.
 * - In organization mode with an org name, the user must belong to the organization.
 *   A resource-group id cannot be checked through `orgs`; it passes on format, and a
 *   refusal on the first request is reported as `PROVIDER_BILLING_REQUIRED`.
 */
export function evaluateWhoAmI(
    who: WhoAmI,
    config: Pick<HuggingFaceProviderConfig, 'billingMode' | 'billTo'>,
    now: Date = new Date(),
): HuggingFaceTokenCheck {
    const token = who.auth?.accessToken;
    const role = token?.role ?? null;
    const org = config.billingMode === 'organization' && config.billTo && billToKind(config.billTo) === 'organization'
        ? config.billTo
        : null;
    const global = token?.fineGrained?.global ?? [];
    // The Hub lists a personal token's account permissions as a scope on the token's own
    // user, not under `global`. That scope counts when the user pays; when an organization
    // pays, the permission must be global or scoped to that organization.
    const scoped = (token?.fineGrained?.scoped ?? []).filter((s) =>
        org !== null
            ? s.entity?.type === 'org' && s.entity?.name === org
            : s.entity?.type === 'user' && typeof who.name === 'string' && s.entity?.name === who.name,
    );
    const inferencePermission =
        global.includes(HF_INFERENCE_PERMISSION) ||
        scoped.some((s) => (s.permissions ?? []).includes(HF_INFERENCE_PERMISSION));
    const orgMember = org === null ? null : (who.orgs ?? []).some((o) => o.name === org);
    const base = { checkedAt: now.toISOString(), tokenRole: role, inferencePermission, orgMember };
    if (role !== 'fineGrained') {
        return {
            ...base,
            ok: false,
            reason:
                `the token is a '${role ?? 'unknown'}' token; create a fine-grained token with the ` +
                '"Make calls to Inference Providers" permission',
        };
    }
    // Membership first: a user outside the organization cannot hold a permission scoped
    // to it, so "lacks the permission" would point the admin at the wrong fix.
    if (orgMember === false) {
        return {
            ...base,
            ok: false,
            reason: `the token's user is not a member of the organization '${org}'`,
        };
    }
    if (!inferencePermission) {
        return {
            ...base,
            ok: false,
            reason: 'the token lacks the "Make calls to Inference Providers" permission',
        };
    }
    return { ...base, ok: true, reason: null };
}

/** The headers a router request carries for billing. Never used on artifacts. */
export function billingHeaders(config: Pick<HuggingFaceProviderConfig, 'billingMode' | 'billTo'>): Record<string, string> {
    return config.billingMode === 'organization' && config.billTo ? { 'X-HF-Bill-To': config.billTo } : {};
}

/** Replace every HF token in `text`. */
export function redactHuggingFaceTokens(text: string): string {
    return text.replace(new RegExp(HF_TOKEN_PATTERN.source, 'g'), 'hf_[REDACTED]');
}
