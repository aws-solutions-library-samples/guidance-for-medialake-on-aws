/**
 * Check a Hugging Face provider's token against its settings.
 *
 * Run when a provider is created, when its credential or billing settings change, and
 * before each catalog sync. Only the outcome is stored (`config.huggingface.tokenCheck`).
 */

import {
    evaluateWhoAmI,
    HF_TOKEN_EXACT,
    type HuggingFaceProviderConfig,
    type HuggingFaceTokenCheck,
} from '../domain/huggingface.js';
import { resolveProviderCredentials } from '../infra/integration-client.js';
import { HuggingFaceHubError, whoAmI } from '../infra/huggingface-hub.js';

export type TokenCheckOutcome =
    | { kind: 'checked'; check: HuggingFaceTokenCheck }
    /** The Hub could not be asked; nothing is known about the token. */
    | { kind: 'unverified'; reason: string };

export interface TokenCheckDeps {
    resolveToken: (credentialRef: string, tenantId: string) => Promise<string | undefined>;
    whoAmI: typeof whoAmI;
    now: () => Date;
}

const defaultDeps: TokenCheckDeps = {
    resolveToken: async (credentialRef, tenantId) =>
        (await resolveProviderCredentials(credentialRef, tenantId)).credentials.apiKey,
    whoAmI,
    now: () => new Date(),
};

export async function checkHuggingFaceToken(
    credentialRef: string,
    tenantId: string,
    settings: Pick<HuggingFaceProviderConfig, 'billingMode' | 'billTo'>,
    deps: TokenCheckDeps = defaultDeps,
): Promise<TokenCheckOutcome> {
    const now = deps.now();
    const refused = (reason: string): TokenCheckOutcome => ({
        kind: 'checked',
        check: {
            checkedAt: now.toISOString(),
            ok: false,
            tokenRole: null,
            inferencePermission: false,
            orgMember: null,
            reason,
        },
    });
    let token: string | undefined;
    try {
        token = await deps.resolveToken(credentialRef, tenantId);
    } catch (error) {
        return { kind: 'unverified', reason: `the credential could not be read (${(error as Error).name})` };
    }
    if (!token || !HF_TOKEN_EXACT.test(token)) {
        return refused('the stored credential is not a Hugging Face token (hf_ followed by 30 or more letters and digits)');
    }
    let who;
    try {
        who = await deps.whoAmI(token);
    } catch (error) {
        const reason = error instanceof HuggingFaceHubError ? error.message : 'whoami-v2 could not be reached';
        return { kind: 'unverified', reason };
    }
    if (who === null) return refused('Hugging Face rejected the token (401)');
    return { kind: 'checked', check: evaluateWhoAmI(who, settings, now) };
}
