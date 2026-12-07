/**
 * Loads the per-deployment end-user salt (see domain/end-user.ts).
 *
 * The secret's ARN arrives as `END_USER_ID_SALT_ARN`; the value is read from Secrets
 * Manager once per container and handed to the domain. Never in the environment: a
 * Lambda's environment is readable by anyone who can describe the function.
 *
 * - No ARN (local runs, tests): ids are hashed unsalted.
 * - ARN set but the read fails: no end-user id is sent, and the next invocation
 *   retries. Provider requests are never failed for this — the id is a courtesy to
 *   the provider's abuse enforcement, not part of the request's meaning.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { GetSecretValueCommand, SecretsManagerClient } from '@aws-sdk/client-secrets-manager';
import { configureEndUserSalt } from '../domain/end-user.js';

const logger = new Logger({ serviceName: 'models-end-user-salt' });

type Fetch = (secretArn: string) => Promise<string | undefined>;

let client: SecretsManagerClient | undefined;
const defaultFetch: Fetch = async (secretArn) => {
    client ??= new SecretsManagerClient({});
    const out = await client.send(new GetSecretValueCommand({ SecretId: secretArn }));
    return out.SecretString;
};
let fetchSecret: Fetch = defaultFetch;
let loaded: Promise<void> | undefined;

/** Visible for testing. */
export function _setSaltFetch(fn: Fetch | undefined): void {
    fetchSecret = fn ?? defaultFetch;
    loaded = undefined;
}

/** The salt from a secret string: `{"salt": "..."}` (what CDK generates) or the raw value. */
export function parseSaltSecret(raw: string | undefined): string | null {
    if (!raw) return null;
    try {
        const parsed = JSON.parse(raw) as { salt?: unknown };
        if (parsed && typeof parsed === 'object' && typeof parsed.salt === 'string') {
            return parsed.salt.length >= 16 ? parsed.salt : null;
        }
    } catch {
        // not JSON: the raw value is the salt
    }
    return raw.length >= 16 ? raw : null;
}

/** Load the salt once per container. Never throws. */
export function loadEndUserSalt(): Promise<void> {
    const arn = process.env.END_USER_ID_SALT_ARN;
    if (!arn) {
        configureEndUserSalt('');
        return Promise.resolve();
    }
    loaded ??= (async () => {
        try {
            const salt = parseSaltSecret(await fetchSecret(arn));
            if (salt === null) throw new Error('secret holds no usable salt');
            configureEndUserSalt(salt);
        } catch (err) {
            configureEndUserSalt(null);
            loaded = undefined; // retry on the next invocation
            logger.warn('End-user salt unavailable; sending no end-user ids', {
                error: err instanceof Error ? err.message : String(err),
            });
        }
    })();
    return loaded;
}
