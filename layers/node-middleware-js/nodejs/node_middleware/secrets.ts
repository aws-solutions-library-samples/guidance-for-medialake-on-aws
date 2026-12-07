/**
 * `{{secrets.NAME}}` placeholder resolution — peer of Python's
 * `medialake_node_core/secrets.py`.
 *
 * - The input config is not mutated; a new object is returned.
 * - Each distinct name is fetched once per call; resolved values are also cached
 *   per warm container for `NODE_SECRET_CACHE_TTL_SECONDS` (default 15 minutes,
 *   `0` disables). A rotated secret stays usable from a warm container for up to
 *   that window. Failures are never cached.
 * - `recordRedactions` is filled with `value -> "secret://NAME"` for every value
 *   substituted, so the resolved config can be persisted in reference form.
 * - A missing or unreadable secret throws `SecretResolutionError` naming the
 *   secret (never its value), with the underlying error as `cause` so a throttle
 *   is still classified as one.
 */

/** Placeholder syntax — identical to Python's `_SECRET_PLACEHOLDER_RE`. */
export const SECRET_PLACEHOLDER_RE = /\{\{\s*secrets\.([A-Za-z0-9_/\-:.]+)\s*\}\}/;

/** Fetch one secret's string value; the seam tests inject. */
export type SecretFetcher = (name: string) => Promise<string | undefined>;

export class SecretResolutionError extends Error {
    secretName: string;
    constructor(secretName: string, reason: string, options?: { cause?: unknown }) {
        super(`Failed to resolve secret '${secretName}': ${reason}`, options);
        this.name = "SecretResolutionError";
        this.secretName = secretName;
    }
}

const DEFAULT_CACHE_TTL_SECONDS = 15 * 60;
const cache = new Map<string, { value: string; expiresAt: number }>();

function cacheTtlMs(): number {
    const raw = process.env.NODE_SECRET_CACHE_TTL_SECONDS;
    if (raw === undefined || raw === "") return DEFAULT_CACHE_TTL_SECONDS * 1000;
    const ttl = Number(raw);
    return Number.isFinite(ttl) ? Math.max(ttl, 0) * 1000 : DEFAULT_CACHE_TTL_SECONDS * 1000;
}

/** Drop every cached secret value. */
export function clearSecretCache(): void {
    cache.clear();
}

/** The durable reference form of a secret — what may be persisted or shown. */
export function secretReference(name: string): string {
    return `secret://${name}`;
}

/** A copy of `value` with resolved secret values replaced by their references. */
export function redactSecretValues<T>(value: T, redactions: Record<string, string>): T {
    const keys = Object.keys(redactions).sort((a, b) => b.length - a.length);
    if (keys.length === 0) return value;
    const walk = (node: unknown): unknown => {
        if (typeof node === "string") {
            if (node in redactions) return redactions[node];
            let out = node;
            for (const secret of keys) if (secret && out.includes(secret)) out = out.split(secret).join(redactions[secret]);
            return out;
        }
        if (Array.isArray(node)) return node.map(walk);
        if (node !== null && typeof node === "object") {
            return Object.fromEntries(Object.entries(node).map(([k, v]) => [k, walk(v)]));
        }
        return node;
    };
    return walk(value) as T;
}

let defaultFetcher: SecretFetcher | undefined;

/** Override the Secrets Manager fetch (tests). `undefined` restores the SDK client. */
export function setSecretFetcher(fetcher: SecretFetcher | undefined): void {
    defaultFetcher = fetcher;
}

async function sdkFetcher(): Promise<SecretFetcher> {
    const { SecretsManagerClient, GetSecretValueCommand } = await import(
        "@aws-sdk/client-secrets-manager"
    );
    const client = new SecretsManagerClient({});
    return async (name) => {
        const resp = await client.send(new GetSecretValueCommand({ SecretId: name }));
        return resp.SecretString;
    };
}

/** Recursively substitute `{{secrets.NAME}}` placeholders in `config`. */
export async function resolveSecrets(
    config: Record<string, unknown>,
    opts: { fetcher?: SecretFetcher; recordRedactions?: Record<string, string> } = {},
): Promise<Record<string, unknown>> {
    const global = new RegExp(SECRET_PLACEHOLDER_RE.source, "g");
    if (!global.test(JSON.stringify(config ?? {}))) return { ...config };

    let fetcher = opts.fetcher ?? defaultFetcher;
    const perCall = new Map<string, string>();
    const record = (name: string, value: string): void => {
        if (opts.recordRedactions && value) opts.recordRedactions[value] = secretReference(name);
    };

    const fetchOne = async (name: string): Promise<string> => {
        const known = perCall.get(name);
        if (known !== undefined) return known;
        const cached = cache.get(name);
        if (cached && cached.expiresAt > Date.now()) {
            perCall.set(name, cached.value);
            record(name, cached.value);
            return cached.value;
        }
        cache.delete(name);
        let value: string | undefined;
        try {
            fetcher ??= await sdkFetcher();
            value = await fetcher(name);
        } catch (err) {
            throw new SecretResolutionError(name, err instanceof Error ? err.name : String(err), { cause: err });
        }
        if (typeof value !== "string") {
            throw new SecretResolutionError(name, "secret has no SecretString (binary secrets are not supported)");
        }
        perCall.set(name, value);
        const ttl = cacheTtlMs();
        if (ttl > 0) cache.set(name, { value, expiresAt: Date.now() + ttl });
        record(name, value);
        return value;
    };

    const resolveString = async (value: string): Promise<unknown> => {
        const matches = [...value.matchAll(new RegExp(SECRET_PLACEHOLDER_RE.source, "g"))];
        if (matches.length === 0) return value;
        if (matches.length === 1 && matches[0][0] === value) return fetchOne(matches[0][1]);
        let out = "";
        let last = 0;
        for (const m of matches) {
            out += value.slice(last, m.index) + (await fetchOne(m[1]));
            last = (m.index ?? 0) + m[0].length;
        }
        return out + value.slice(last);
    };

    const walk = async (node: unknown): Promise<unknown> => {
        if (typeof node === "string") return resolveString(node);
        if (Array.isArray(node)) {
            const out: unknown[] = [];
            for (const item of node) out.push(await walk(item));
            return out;
        }
        if (node !== null && typeof node === "object") {
            const out: Record<string, unknown> = {};
            for (const [k, v] of Object.entries(node)) out[k] = await walk(v);
            return out;
        }
        return node;
    };
    return (await walk(config)) as Record<string, unknown>;
}
