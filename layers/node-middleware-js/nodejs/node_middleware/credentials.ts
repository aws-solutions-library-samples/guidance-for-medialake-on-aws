/**
 * A node's API keys: bound at deploy, read on first use, never written anywhere —
 * peer of Python's `medialake_node_core/credentials.py`.
 *
 * The deploy step sets ONE environment variable on the node's Lambda:
 *
 *     ML_NODE_INTEGRATIONS = {"<field>": {"integrationId", "secretArn",
 *                             "authMethod", "provider", "hosts": [...]}}
 *
 * ARNs only. A node then does:
 *
 *     const cred = await ctx.credentials.optional("smithsonianIntegration"); // null if unbound
 *     if (cred) await ctx.external_http.get(url, { auth: cred.asHeader("X-Api-Key") });
 *
 * Values are fetched lazily (`AWSCURRENT` only), cached per warm container for
 * `NODE_SECRET_CACHE_TTL_SECONDS`, and registered with the invocation's redactor
 * the moment they are read — on a cache hit too. `refresh` re-reads a secret and
 * reports whether its version changed, which `ExternalHttp` uses to retry once
 * after a provider rejects a key that has just been rotated.
 */

import { NodeCredentialError } from "./errors.ts";
import * as redaction from "./redaction.ts";

export const ENV_VAR = "ML_NODE_INTEGRATIONS";

const SECRET_KEY_BY_METHOD: Record<string, string> = {
    api_key: "apiKey",
    opaque: "value",
    basic_auth: "password",
};

const DEFAULT_TTL_SECONDS = 15 * 60;
/** IAM is eventually consistent: the first run after a deploy can see AccessDenied briefly. */
const ACCESS_DENIED_BACKOFF_MS = [1000, 2000, 3000];

function ttlMs(): number {
    const raw = process.env.NODE_SECRET_CACHE_TTL_SECONDS;
    if (raw === undefined || raw === "") return DEFAULT_TTL_SECONDS * 1000;
    const ttl = Number(raw);
    return Number.isFinite(ttl) ? Math.max(ttl, 0) * 1000 : DEFAULT_TTL_SECONDS * 1000;
}

/** One bound field, as the deploy step described it. ARNs and ids only. */
export interface Binding {
    field: string;
    integrationId: string;
    secretArn: string;
    authMethod: string;
    provider: string;
    hosts: string[];
}

export function bindingFromEnv(field: string, raw: unknown): Binding {
    if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
        throw new Error(`binding for '${field}' is not an object`);
    }
    const r = raw as Record<string, unknown>;
    const arn = String(r.secretArn ?? "").trim();
    if (!arn.startsWith("arn:aws:secretsmanager:")) throw new Error(`binding for '${field}' has no secret ARN`);
    const hosts = r.hosts ?? [];
    if (!Array.isArray(hosts)) throw new Error(`binding for '${field}' has malformed hosts`);
    return {
        field,
        integrationId: String(r.integrationId ?? ""),
        secretArn: arn,
        authMethod: String(r.authMethod ?? "api_key"),
        provider: String(r.provider ?? ""),
        hosts: hosts.map((h) => String(h).trim().toLowerCase()).filter(Boolean),
    };
}

/** A usable secret. Opaque: it prints as nothing and refuses to serialise. */
export class Credential {
    readonly #binding: Binding;
    readonly #secret: string;
    readonly #username: string | null;
    readonly versionId: string;

    constructor(binding: Binding, secret: string, opts: { versionId: string; username?: string | null }) {
        this.#binding = binding;
        this.#secret = secret;
        this.#username = opts.username ?? null;
        this.versionId = opts.versionId;
    }

    get field(): string {
        return this.#binding.field;
    }
    get provider(): string {
        return this.#binding.provider;
    }
    get integrationId(): string {
        return this.#binding.integrationId;
    }
    get authMethod(): string {
        return this.#binding.authMethod;
    }
    get hosts(): readonly string[] {
        return this.#binding.hosts;
    }
    get username(): string | null {
        return this.#username;
    }
    /** The raw value, for the rare node that must sign with it. Already registered for redaction. */
    get secret(): string {
        return this.#secret;
    }

    asHeader(name: string, prefix = ""): Auth {
        return new Auth(this, { placement: "header", name, prefix });
    }
    asBearer(): Auth {
        return new Auth(this, { placement: "header", name: "Authorization", prefix: "Bearer " });
    }
    asBasic(): Auth {
        if (this.#username === null) throw new NodeCredentialError(`integration '${this.field}' holds no username`);
        return new Auth(this, { placement: "basic", name: "Authorization", prefix: "Basic " });
    }
    asQuery(param: string): Auth {
        return new Auth(this, { placement: "query", name: param });
    }

    toString(): string {
        return `Credential(field='${this.field}', provider='${this.provider}', version='${this.versionId.slice(0, 8)}', value=<redacted>)`;
    }
    toJSON(): never {
        throw new TypeError("a Credential cannot be serialised");
    }
    [Symbol.for("nodejs.util.inspect.custom")](): string {
        return this.toString();
    }
}

/** Where a credential goes on a request, and which hosts it may go to. */
export class Auth {
    readonly credential: Credential;
    readonly placement: "header" | "basic" | "query";
    readonly name: string;
    readonly prefix: string;

    constructor(credential: Credential, opts: { placement: "header" | "basic" | "query"; name: string; prefix?: string }) {
        this.credential = credential;
        this.placement = opts.placement;
        this.name = opts.name;
        this.prefix = opts.prefix ?? "";
    }

    allows(host: string | null | undefined): boolean {
        return Boolean(host) && this.credential.hosts.includes(String(host).toLowerCase());
    }

    header(): [string, string] | null {
        if (this.placement === "header") return [this.name, `${this.prefix}${this.credential.secret}`];
        if (this.placement === "basic") {
            const raw = Buffer.from(`${this.credential.username}:${this.credential.secret}`).toString("base64");
            return [this.name, `${this.prefix}${raw}`];
        }
        return null;
    }

    query(): [string, string] | null {
        return this.placement === "query" ? [this.name, this.credential.secret] : null;
    }

    withCredential(credential: Credential): Auth {
        return new Auth(credential, { placement: this.placement, name: this.name, prefix: this.prefix });
    }

    toString(): string {
        return `Auth(${this.placement}:${this.name}, field='${this.credential.field}')`;
    }
    toJSON(): string {
        return this.toString();
    }
}

/** Reads one secret version: the seam tests inject. */
export type SecretVersionFetcher = (
    arn: string,
) => Promise<{ SecretString?: string; VersionId?: string }>;

const credentialCache = new Map<string, { credential: Credential; expiresAt: number }>();

export function clearCredentialCache(): void {
    credentialCache.clear();
}

function errorCode(err: unknown): string {
    const e = err as { name?: unknown; Code?: unknown } | null;
    if (typeof e?.Code === "string") return e.Code;
    if (typeof e?.name === "string") return e.name;
    return "Error";
}

function fetchFailure(label: string, code: string): string {
    switch (code) {
        case "AccessDeniedException":
            return `${label} could not be read: access denied. The pipeline may need redeploying after its integrations changed`;
        case "ResourceNotFoundException":
            return `${label} no longer exists`;
        case "InvalidRequestException":
            return `${label} has been deleted`;
        case "DecryptionFailure":
            return `${label} could not be decrypted`;
        default:
            return `${label} could not be read (${code})`;
    }
}

function parseSecret(authMethod: string, secretString: string, label: string): [string, string | null] {
    const key = SECRET_KEY_BY_METHOD[authMethod];
    if (key === undefined) {
        throw new NodeCredentialError(`${label} uses auth method '${authMethod}', which pipeline nodes do not support yet`);
    }
    const text = secretString.trim();
    let parsed: unknown = null;
    if (text.startsWith("{")) {
        try {
            parsed = JSON.parse(text);
        } catch {
            parsed = null;
        }
    }
    if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
        const p = parsed as Record<string, unknown>;
        const value = p[key];
        if (typeof value !== "string" || !value.trim()) throw new NodeCredentialError(`${label} is missing its '${key}' value`);
        let username: string | null = null;
        if (authMethod === "basic_auth") {
            username = String(p.username ?? "");
            if (!username) throw new NodeCredentialError(`${label} is missing its 'username' value`);
        }
        return [value.trim(), username];
    }
    if (authMethod === "basic_auth") throw new NodeCredentialError(`${label} is not a username/password pair`);
    return [text, null];
}

/** `ctx.credentials` — the node's bound credentials. */
export class CredentialStore {
    private readonly env: Record<string, string | undefined>;
    private fetcher: SecretVersionFetcher | undefined;
    private readonly sleep: (ms: number) => Promise<void>;
    private bindings: Map<string, Binding> | null = null;
    private bindingError: string | null = null;
    private readonly usedByField = new Map<string, { field: string; integration_id: string; version_id: string }>();

    constructor(opts: {
        env?: Record<string, string | undefined>;
        fetcher?: SecretVersionFetcher;
        sleep?: (ms: number) => Promise<void>;
    } = {}) {
        this.env = opts.env ?? process.env;
        this.fetcher = opts.fetcher;
        this.sleep = opts.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms)));
    }

    private loadBindings(): Map<string, Binding> {
        if (this.bindings !== null) return this.bindings;
        const raw = this.env[ENV_VAR] ?? "";
        const out = new Map<string, Binding>();
        if (raw) {
            try {
                const parsed = JSON.parse(raw);
                if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("not an object");
                for (const [field, value] of Object.entries(parsed)) out.set(field, bindingFromEnv(field, value));
            } catch (err) {
                this.bindingError = `this node's integration bindings are malformed (${err instanceof Error ? err.message : String(err)})`;
                out.clear();
            }
        }
        this.bindings = out;
        return out;
    }

    bound(field: string): boolean {
        return this.loadBindings().has(field);
    }

    get fields(): string[] {
        return [...this.loadBindings().keys()];
    }

    /** `[{field, integration_id, version_id}]` for every credential this run read. Identifiers only. */
    get used(): Array<{ field: string; integration_id: string; version_id: string }> {
        return [...this.usedByField.values()];
    }

    /** The credential, or null when unbound. Throws when a binding exists but cannot be read. */
    async optional(field: string): Promise<Credential | null> {
        const binding = this.binding(field, false);
        return binding === null ? null : this.get(binding);
    }

    async require(field: string): Promise<Credential> {
        return this.get(this.binding(field, true)!);
    }

    /** Re-read `credential`'s secret; the new credential if its version changed. */
    async refresh(credential: Credential): Promise<Credential | null> {
        const binding = this.loadBindings().get(credential.field);
        if (!binding) return null;
        const fresh = await this.get(binding, true);
        return fresh.versionId !== credential.versionId ? fresh : null;
    }

    /** The newest value already known for the field — never a fetch. */
    latest(credential: Credential): Credential {
        const binding = this.loadBindings().get(credential.field);
        if (!binding) return credential;
        const entry = credentialCache.get(binding.secretArn);
        if (!entry || entry.credential.field !== credential.field) return credential;
        if (entry.credential.versionId === credential.versionId) return credential;
        this.register(entry.credential);
        return entry.credential;
    }

    private binding(field: string, required: boolean): Binding | null {
        const bindings = this.loadBindings();
        if (this.bindingError) throw new NodeCredentialError(this.bindingError);
        const binding = bindings.get(field) ?? null;
        if (binding === null && required) {
            throw new NodeCredentialError(
                `integration '${field}' is not configured for this node — choose one in the node's settings and redeploy the pipeline`,
            );
        }
        return binding;
    }

    private async defaultFetcher(): Promise<SecretVersionFetcher> {
        if (this.fetcher) return this.fetcher;
        const { SecretsManagerClient, GetSecretValueCommand } = await import("@aws-sdk/client-secrets-manager");
        const client = new SecretsManagerClient({});
        this.fetcher = async (arn) => {
            const resp = await client.send(new GetSecretValueCommand({ SecretId: arn, VersionStage: "AWSCURRENT" }));
            return { SecretString: resp.SecretString, VersionId: resp.VersionId };
        };
        return this.fetcher;
    }

    private async get(binding: Binding, force = false): Promise<Credential> {
        const now = Date.now();
        if (!force) {
            const entry = credentialCache.get(binding.secretArn);
            if (entry && entry.expiresAt > now && entry.credential.field === binding.field) {
                this.register(entry.credential);
                return entry.credential;
            }
        }
        const credential = await this.fetch(binding);
        const ttl = ttlMs();
        if (ttl > 0) credentialCache.set(binding.secretArn, { credential, expiresAt: now + ttl });
        this.register(credential);
        return credential;
    }

    private register(credential: Credential): void {
        const red = redaction.current();
        if (red) {
            red.register(credential.secret, { label: credential.field });
            if (credential.username !== null) {
                const raw = Buffer.from(`${credential.username}:${credential.secret}`).toString("base64");
                red.register(raw, { label: credential.field });
            }
        }
        this.usedByField.set(credential.field, {
            field: credential.field,
            integration_id: credential.integrationId,
            version_id: credential.versionId,
        });
    }

    private async fetch(binding: Binding): Promise<Credential> {
        const label = `integration '${binding.field}' (${binding.integrationId || "unknown id"})`;
        const fetcher = await this.defaultFetcher();
        let response: { SecretString?: string; VersionId?: string } | null = null;
        for (let attempt = 0; attempt <= ACCESS_DENIED_BACKOFF_MS.length; attempt++) {
            try {
                response = await fetcher(binding.secretArn);
                break;
            } catch (err) {
                const code = errorCode(err);
                if (code === "AccessDeniedException" && attempt < ACCESS_DENIED_BACKOFF_MS.length) {
                    await this.sleep(ACCESS_DENIED_BACKOFF_MS[attempt]);
                    continue;
                }
                // The underlying error is not attached: it can quote the ARN and
                // request ids, and the message above already names the cause.
                throw new NodeCredentialError(fetchFailure(label, code));
            }
        }
        const secretString = response?.SecretString;
        if (typeof secretString !== "string" || !secretString.trim()) throw new NodeCredentialError(`${label} holds no value`);
        const [secret, username] = parseSecret(binding.authMethod, secretString, label);
        if (secret.length < redaction.MIN_SECRET_LENGTH) {
            throw new NodeCredentialError(
                `${label} holds a value shorter than ${redaction.MIN_SECRET_LENGTH} characters, which cannot be handled safely`,
            );
        }
        return new Credential(binding, secret, { versionId: String(response?.VersionId ?? ""), username });
    }
}
