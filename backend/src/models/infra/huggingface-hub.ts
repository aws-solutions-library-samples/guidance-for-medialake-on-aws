/**
 * The Hub calls a Hugging Face inference token is allowed to make outside the router:
 * `whoami-v2` only. The URL is a constant; nothing here takes a host from
 * configuration or a request.
 */

import { HF_HUB_HOST, redactHuggingFaceTokens, type WhoAmI } from '../domain/huggingface.js';

export const WHOAMI_URL = `https://${HF_HUB_HOST}/api/whoami-v2`;
const TIMEOUT_MS = 10_000;

export class HuggingFaceHubError extends Error {
    constructor(
        message: string,
        readonly status: number | null,
    ) {
        super(message);
        this.name = 'HuggingFaceHubError';
    }
}

/** Assert a URL is https on exactly `host` before a token is attached to it. */
export function assertTokenHost(url: string, host: string): void {
    const parsed = new URL(url);
    if (parsed.protocol !== 'https:' || parsed.hostname !== host || parsed.port !== '') {
        throw new Error(`refusing to send a Hugging Face token to ${parsed.protocol}//${parsed.host}`);
    }
}

/**
 * Ask the Hub who a token belongs to and what it may do.
 *
 * A 401 is answered (the token is wrong), not thrown, as `null`; any other failure is a
 * `HuggingFaceHubError` whose message never contains the token.
 */
export async function whoAmI(token: string, fetchImpl: typeof fetch = fetch): Promise<WhoAmI | null> {
    assertTokenHost(WHOAMI_URL, HF_HUB_HOST);
    let response: Response;
    try {
        response = await fetchImpl(WHOAMI_URL, {
            method: 'GET',
            headers: { Authorization: `Bearer ${token}` },
            redirect: 'error',
            signal: AbortSignal.timeout(TIMEOUT_MS),
        });
    } catch (error) {
        const reason = error instanceof Error ? error.message : String(error);
        throw new HuggingFaceHubError(`whoami-v2 failed: ${redactHuggingFaceTokens(reason)}`, null);
    }
    if (response.status === 401) return null;
    if (!response.ok) {
        throw new HuggingFaceHubError(`whoami-v2 returned ${response.status}`, response.status);
    }
    return (await response.json()) as WhoAmI;
}
