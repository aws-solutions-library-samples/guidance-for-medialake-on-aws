/**
 * `ctx.external_http` — calling third-party APIs, with or without an API key.
 * Peer of Python's `medialake_node_core/external_http.py`; same policy, same
 * messages.
 *
 * `signedFetch` (http.ts) SigV4-signs with the node role's credentials, so it must
 * only ever reach Media Lake's own services. This client never signs and is built
 * to be pointed at URLs a third party chose.
 *
 * Fetch policy, on every hop including redirects:
 * - https only;
 * - the host must resolve ONLY to public addresses (loopback, private, link-local
 *   incl. 169.254.169.254, CGNAT, multicast, reserved, NAT64/6to4 are refused) —
 *   every address the name returns, not just the first;
 * - the connection goes TO the address that was checked (a `lookup` override), so
 *   a name cannot pass and then resolve elsewhere; TLS still verifies the
 *   certificate against the hostname via SNI;
 * - redirects are followed by hand, at most 4, each hop checked again;
 * - the body is read to a byte ceiling; an over-large Content-Length is refused
 *   first, and `Accept-Encoding: identity` keeps the ceiling honest;
 * - 429 (any method) and 5xx (GET/HEAD only) are retried with backoff, honouring
 *   Retry-After up to 10s, never past the deadline.
 *
 * Credentials travel only as `auth`: refused unless the URL's host is one the
 * field declares; re-sent across a redirect only to the same origin; a hop that
 * carries a registered secret anywhere else (URL, headers, body) is refused; a
 * query-string key is added per hop and stripped from `Response.url`; on a
 * 401/403 from an allowed host the secret is re-read and, if it was rotated,
 * the request retried once.
 *
 * Non-2xx responses are RETURNED. Only a policy violation (`FetchRefusedError`,
 * permanent) or exhausted retries/deadline (`TransientFetchError`, retryable)
 * throws.
 */

import { lookup as dnsLookup } from "node:dns/promises";
import { request as httpsRequest } from "node:https";
import { isIP } from "node:net";

import * as callRecorder from "./call_recorder.ts";
import type { Auth, CredentialStore } from "./credentials.ts";
import * as redaction from "./redaction.ts";

export const DEFAULT_USER_AGENT =
    "MediaLake-Node/1.0 (+https://github.com/aws-solutions-library-samples/guidance-for-media-lake-on-aws)";

const RETRY_STATUSES = new Set([429, 500, 502, 503, 504]);
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
const AUTH_REJECTED = new Set([401, 403]);
const IDEMPOTENT = new Set(["GET", "HEAD"]);
const MAX_REDIRECTS = 4;
const MAX_RETRY_AFTER_SECONDS = 10;
const DEFAULT_MAX_BYTES = 4 * 1024 * 1024;

/** The URL, where it led, or what it would have carried broke policy. Never retried. */
export class FetchRefusedError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "FetchRefusedError";
    }
}

/** The target could not be reached, or kept refusing, within the budget. */
export class TransientFetchError extends Error {
    status: number | null;
    retryAfter: string | null;
    constructor(message: string, opts: { status?: number | null; retryAfter?: string | null } = {}) {
        super(message);
        this.name = "TransientFetchError";
        this.status = opts.status ?? null;
        this.retryAfter = opts.retryAfter ?? null;
    }
}

export class ExternalResponse {
    readonly status: number;
    /** The final URL, with any query-string credential removed. */
    readonly url: string;
    readonly body: Uint8Array;
    readonly headers: Record<string, string>;

    constructor(status: number, url: string, body: Uint8Array, headers: Record<string, string> = {}) {
        this.status = status;
        this.url = url;
        this.body = body;
        this.headers = headers;
    }
    get ok(): boolean {
        return this.status >= 200 && this.status < 300;
    }
    get host(): string {
        return hostOf(this.url);
    }
    text(): string {
        return new TextDecoder().decode(this.body);
    }
    json(): unknown {
        try {
            return JSON.parse(this.text());
        } catch {
            throw new TransientFetchError(`${this.host} returned non-JSON`);
        }
    }
}

// ---------------------------------------------------------------------------
// Address policy
// ---------------------------------------------------------------------------

function ipv4ToInt(address: string): number {
    return address.split(".").reduce((acc, octet) => (acc << 8) + Number(octet), 0) >>> 0;
}

/** Non-global IPv4 ranges (IANA special-purpose registry), multicast and reserved. */
const IPV4_REFUSED: Array<[string, number]> = [
    ["0.0.0.0", 8],
    ["10.0.0.0", 8],
    ["100.64.0.0", 10],
    ["127.0.0.0", 8],
    ["169.254.0.0", 16],
    ["172.16.0.0", 12],
    ["192.0.0.0", 24],
    ["192.0.2.0", 24],
    ["192.88.99.0", 24],
    ["192.168.0.0", 16],
    ["198.18.0.0", 15],
    ["198.51.100.0", 24],
    ["203.0.113.0", 24],
    ["224.0.0.0", 4],
    ["240.0.0.0", 4],
];

function ipv4IsPublic(address: string): boolean {
    const value = ipv4ToInt(address);
    return !IPV4_REFUSED.some(([base, bits]) => {
        const mask = bits === 0 ? 0 : (~0 << (32 - bits)) >>> 0;
        return (value & mask) === (ipv4ToInt(base) & mask);
    });
}

/** Expand an IPv6 address into 8 16-bit groups (embedded IPv4 tail supported). */
function ipv6Groups(address: string): number[] | null {
    let text = address.toLowerCase();
    const v4 = /(\d+\.\d+\.\d+\.\d+)$/.exec(text);
    if (v4) {
        const n = ipv4ToInt(v4[1]);
        text = text.slice(0, -v4[1].length) + `${(n >>> 16).toString(16)}:${(n & 0xffff).toString(16)}`;
    }
    const [head, tail] = text.split("::");
    const h = head ? head.split(":") : [];
    const t = tail !== undefined && tail !== "" ? tail.split(":") : [];
    const missing = 8 - h.length - t.length;
    if (text.includes("::") ? missing < 1 : h.length !== 8) return null;
    const groups = [...h, ...Array(text.includes("::") ? missing : 0).fill("0"), ...t].map((g) => parseInt(g, 16));
    return groups.length === 8 && groups.every((g) => Number.isInteger(g) && g >= 0 && g <= 0xffff) ? groups : null;
}

function ipv6IsPublic(address: string): boolean {
    const g = ipv6Groups(address);
    if (g === null) return false;
    // IPv4-mapped (::ffff:a.b.c.d) is judged as the IPv4 address it wraps.
    if (g.slice(0, 5).every((x) => x === 0) && g[5] === 0xffff) {
        return ipv4IsPublic(`${g[6] >> 8}.${g[6] & 0xff}.${g[7] >> 8}.${g[7] & 0xff}`);
    }
    // Global unicast is 2000::/3 only; everything else (::, ::1, fc00::/7,
    // fe80::/10, ff00::/8, ...) is refused.
    if ((g[0] & 0xe000) !== 0x2000) return false;
    // Inside 2000::/3: refuse documentation, 6to4 and Teredo/ORCHID (2001::/23),
    // which can embed or reach a private IPv4 address.
    if (g[0] === 0x2001 && g[1] === 0x0db8) return false;
    if (g[0] === 0x2002) return false;
    if (g[0] === 0x2001 && g[1] < 0x0200) return false;
    return true;
}

/**
 * Whether `address` is globally routable unicast. Deliberately at least as strict
 * as Python's `ipaddress.is_global` check: an address either runtime refuses is
 * never reachable.
 */
export function isPublicAddress(address: string): boolean {
    const bare = address.split("%", 1)[0];
    const family = isIP(bare);
    if (family === 4) return ipv4IsPublic(bare);
    if (family === 6) {
        // NAT64 (64:ff9b::/96) reaches IPv4 space through a translator.
        const g = ipv6Groups(bare);
        if (g && g[0] === 0x64 && g[1] === 0xff9b) return false;
        return ipv6IsPublic(bare);
    }
    return false;
}

// ---------------------------------------------------------------------------
// URL helpers
// ---------------------------------------------------------------------------

function hostOf(url: string): string {
    try {
        return new URL(url).hostname.replace(/^\[|\]$/g, "") || "<no host>";
    } catch {
        return "<unparseable URL>";
    }
}

function originOf(url: string): string {
    const u = new URL(url);
    return `${u.protocol}//${u.hostname.toLowerCase()}:${u.port || "443"}`;
}

function withoutParam(url: string, name: string): string {
    const u = new URL(url);
    if (!u.searchParams.has(name)) return url;
    u.searchParams.delete(name);
    return u.toString();
}

function withParam(url: string, name: string, value: string): string {
    const u = new URL(url);
    u.searchParams.append(name, value);
    return u.toString();
}

function retryAfterSeconds(headers: Record<string, string>): number | null {
    const raw = headers["retry-after"];
    if (!raw) return null;
    const n = Number(raw.trim());
    return Number.isFinite(n) ? Math.max(0, Math.min(n, MAX_RETRY_AFTER_SECONDS)) : null;
}

// ---------------------------------------------------------------------------
// Transport (injectable)
// ---------------------------------------------------------------------------

export interface HopRequest {
    host: string;
    /** The pre-checked address the connection must go to. */
    address: string;
    port: number;
    method: string;
    path: string;
    headers: Record<string, string>;
    body: Uint8Array | null;
    timeoutMs: number;
    maxBytes: number;
}

export interface HopResponse {
    status: number;
    headers: Record<string, string>;
    body: Uint8Array;
}

export type Resolver = (host: string) => Promise<string[]>;
export type Transport = (req: HopRequest) => Promise<HopResponse>;

const defaultResolver: Resolver = async (host) => {
    const results = await dnsLookup(host, { all: true, verbatim: true });
    return [...new Set(results.map((r) => r.address))];
};

/** HTTPS to the pinned address, certificate verified against the hostname. */
const defaultTransport: Transport = (req) =>
    new Promise((resolve, reject) => {
        const family = isIP(req.address) || 4;
        const r = httpsRequest(
            {
                host: req.host,
                // SNI carries hostnames only (RFC 6066); Node warns (DEP0123) on an
                // IP literal. The certificate is still checked against `host`.
                ...(isIP(req.host) ? {} : { servername: req.host }),
                port: req.port,
                method: req.method,
                path: req.path,
                headers: req.headers,
                timeout: req.timeoutMs,
                // Connect to the address that passed the policy check, never a
                // fresh resolution (DNS rebinding).
                lookup: (_hostname, options, callback) => {
                    if ((options as { all?: boolean }).all) {
                        (callback as (e: null, a: Array<{ address: string; family: number }>) => void)(null, [
                            { address: req.address, family },
                        ]);
                    } else {
                        (callback as (e: null, a: string, f: number) => void)(null, req.address, family);
                    }
                },
            },
            (res) => {
                const headers: Record<string, string> = {};
                for (const [k, v] of Object.entries(res.headers)) {
                    if (v !== undefined) headers[k.toLowerCase()] = Array.isArray(v) ? v.join(", ") : String(v);
                }
                const declared = headers["content-length"];
                if (declared && /^\d+$/.test(declared) && Number(declared) > req.maxBytes) {
                    res.destroy();
                    reject(new FetchRefusedError(`${req.host} declared ${declared} bytes, over ${req.maxBytes}`));
                    return;
                }
                const chunks: Buffer[] = [];
                let total = 0;
                res.on("data", (chunk: Buffer) => {
                    total += chunk.length;
                    if (total > req.maxBytes) {
                        res.destroy();
                        reject(new FetchRefusedError(`${req.host} sent more than ${req.maxBytes} bytes`));
                        return;
                    }
                    chunks.push(chunk);
                });
                res.on("end", () => resolve({ status: res.statusCode ?? 0, headers, body: new Uint8Array(Buffer.concat(chunks)) }));
                res.on("error", reject);
            },
        );
        r.on("timeout", () => r.destroy(Object.assign(new Error("timeout"), { name: "TimeoutError" })));
        r.on("error", reject);
        if (req.body) r.write(req.body);
        r.end();
    });

// ---------------------------------------------------------------------------
// The client
// ---------------------------------------------------------------------------

/** The real transport, for tests that exercise it against a local socket. */
export const _defaultTransportForTests: Transport = defaultTransport;

export interface RequestOptions {
    auth?: Auth | null;
    params?: Record<string, string | number | boolean>;
    headers?: Record<string, string>;
    body?: Uint8Array | string | null;
    accept?: string;
    maxBytes?: number;
}

/** Which secrets a hop may not carry outside `auth`. */
class Guard {
    private readonly own: redaction.Redactor | null;
    constructor(auth: Auth | null) {
        this.own = null;
        if (auth) {
            this.own = new redaction.Redactor();
            this.own.register(auth.credential.secret, { label: auth.credential.field });
        }
    }
    carriesSecret(...parts: Array<string | Uint8Array | null | undefined>): boolean {
        const checkers = [redaction.current(), this.own].filter((r): r is redaction.Redactor => Boolean(r?.active));
        return checkers.some((c) => parts.some((p) => p && c.contains(p)));
    }
}

export class ExternalHttp {
    readonly credentials: CredentialStore | null;
    readonly userAgent: string;
    readonly timeoutMs: number;
    readonly maxRetries: number;
    /** Absolute deadline, on `Date.now()`'s scale; null means none. */
    readonly deadline: number | null;
    private readonly resolve: Resolver;
    private readonly transport: Transport;
    private readonly sleep: (ms: number) => Promise<void>;

    constructor(opts: {
        credentials?: CredentialStore | null;
        userAgent?: string;
        timeoutMs?: number;
        maxRetries?: number;
        deadline?: number | null;
        resolver?: Resolver;
        transport?: Transport;
        sleep?: (ms: number) => Promise<void>;
    } = {}) {
        this.credentials = opts.credentials ?? null;
        this.userAgent = opts.userAgent ?? DEFAULT_USER_AGENT;
        this.timeoutMs = opts.timeoutMs ?? 12_000;
        this.maxRetries = opts.maxRetries ?? 2;
        this.deadline = opts.deadline ?? null;
        this.resolve = opts.resolver ?? defaultResolver;
        this.transport = opts.transport ?? defaultTransport;
        this.sleep = opts.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms)));
    }

    /** A copy with different defaults. `budgetMs` can only SHORTEN the deadline. */
    withOptions(opts: { userAgent?: string; timeoutMs?: number; maxRetries?: number; budgetMs?: number }): ExternalHttp {
        let deadline = this.deadline;
        if (opts.budgetMs !== undefined) {
            const candidate = Date.now() + Math.max(opts.budgetMs, 0);
            deadline = deadline === null ? candidate : Math.min(deadline, candidate);
        }
        return new ExternalHttp({
            credentials: this.credentials,
            userAgent: opts.userAgent ?? this.userAgent,
            timeoutMs: opts.timeoutMs ?? this.timeoutMs,
            maxRetries: opts.maxRetries ?? this.maxRetries,
            deadline,
            resolver: this.resolve,
            transport: this.transport,
            sleep: this.sleep,
        });
    }

    /** Milliseconds left before the deadline, or null when there is none. */
    remainingMs(): number | null {
        return this.deadline === null ? null : this.deadline - Date.now();
    }

    get(url: string, opts: RequestOptions = {}): Promise<ExternalResponse> {
        return this.request("GET", url, opts);
    }

    /** `get` expecting JSON: `[status, parsed]`; parsed is null off 2xx. */
    async getJson(url: string, opts: RequestOptions = {}): Promise<[number, unknown]> {
        const result = await this.get(url, { accept: "application/json", ...opts });
        return [result.status, result.ok ? result.json() : null];
    }

    postJson(url: string, payload: unknown, opts: RequestOptions = {}): Promise<ExternalResponse> {
        return this.request("POST", url, {
            accept: "application/json",
            ...opts,
            headers: { "Content-Type": "application/json", ...(opts.headers ?? {}) },
            body: JSON.stringify(payload),
        });
    }

    async request(method: string, url: string, opts: RequestOptions = {}): Promise<ExternalResponse> {
        method = method.toUpperCase();
        if (opts.params && Object.keys(opts.params).length > 0) {
            const u = new URL(url);
            for (const [k, v] of Object.entries(opts.params)) u.searchParams.append(k, String(v));
            url = u.toString();
        }
        let auth = opts.auth ?? null;
        if (auth && !auth.allows(hostOf(url))) {
            throw new FetchRefusedError(
                `the credential for '${auth.credential.field}' may not be sent to ${hostOf(url)}; ` +
                    `its manifest field allows ${JSON.stringify(auth.credential.hosts)}`,
            );
        }
        if (auth && this.credentials) {
            const newest = this.credentials.latest(auth.credential);
            if (newest !== auth.credential) auth = auth.withCredential(newest);
        }
        const body = typeof opts.body === "string" ? new TextEncoder().encode(opts.body) : (opts.body ?? null);
        const send = (a: Auth | null) =>
            this.withRetries(method, url, a, { ...(opts.headers ?? {}) }, body, opts.accept ?? "*/*", opts.maxBytes ?? DEFAULT_MAX_BYTES);
        let result = await send(auth);
        if (auth && this.credentials && AUTH_REJECTED.has(result.status) && auth.allows(result.host)) {
            const fresh = await this.credentials.refresh(auth.credential);
            if (fresh) result = await send(auth.withCredential(fresh));
        }
        return result;
    }

    private checkBudget(url: string): void {
        const left = this.remainingMs();
        if (left !== null && left <= 0) throw new TransientFetchError(`time budget exhausted before calling ${hostOf(url)}`);
    }

    private bounded(ms: number): number {
        const left = this.remainingMs();
        return Math.max(0, left === null ? ms : Math.min(ms, left));
    }

    private async withRetries(
        method: string,
        url: string,
        auth: Auth | null,
        headers: Record<string, string>,
        body: Uint8Array | null,
        accept: string,
        maxBytes: number,
    ): Promise<ExternalResponse> {
        let lastError = "";
        let lastStatus: number | null = null;
        let lastRetryAfter: string | null = null;
        for (let attempt = 0; attempt <= this.maxRetries; attempt++) {
            this.checkBudget(url);
            let delayMs: number;
            try {
                const result = await this.follow(method, url, auth, headers, body, accept, maxBytes);
                const retryable = result.status === 429 || (RETRY_STATUSES.has(result.status) && IDEMPOTENT.has(method));
                if (!retryable) return result;
                lastError = `HTTP ${result.status}`;
                lastStatus = result.status;
                lastRetryAfter = result.headers["retry-after"] ?? null;
                const ra = retryAfterSeconds(result.headers);
                delayMs = ra !== null ? ra * 1000 : 500 * 2 ** attempt;
            } catch (err) {
                if (err instanceof FetchRefusedError) throw err;
                // The error's own text can quote the URL; keep only its name.
                lastError = err instanceof Error ? err.name : "Error";
                if (!IDEMPOTENT.has(method)) throw new TransientFetchError(`${hostOf(url)} failed: ${lastError}`);
                delayMs = 500 * 2 ** attempt;
            }
            if (attempt < this.maxRetries) await this.sleep(this.bounded(delayMs));
        }
        throw new TransientFetchError(`${hostOf(url)} unreachable after ${this.maxRetries + 1} attempts: ${lastError}`, {
            status: lastStatus,
            retryAfter: lastRetryAfter,
        });
    }

    private async follow(
        method: string,
        url: string,
        auth: Auth | null,
        headers: Record<string, string>,
        body: Uint8Array | null,
        accept: string,
        maxBytes: number,
    ): Promise<ExternalResponse> {
        const guard = new Guard(auth);
        const origin = originOf(url);
        let current = url;
        let hopAuth = auth;
        for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
            const { status, headers: responseHeaders, body: data } = await this.one(
                method, current, hopAuth, headers, body, accept, maxBytes, guard,
            );
            const location = responseHeaders.location;
            if (REDIRECT_STATUSES.has(status) && location) {
                current = new URL(location, current).toString();
                if (hopAuth && hopAuth.placement === "query") current = withoutParam(current, hopAuth.name);
                if (hopAuth && originOf(current) !== origin) hopAuth = null;
                if (status === 303 || ((status === 301 || status === 302) && method === "POST")) {
                    method = "GET";
                    body = null;
                }
                continue;
            }
            const final = auth && auth.placement === "query" ? withoutParam(current, auth.name) : current;
            return new ExternalResponse(status, final, data, responseHeaders);
        }
        throw new FetchRefusedError(`more than ${MAX_REDIRECTS} redirects from ${hostOf(url)}`);
    }

    private async one(
        method: string,
        url: string,
        auth: Auth | null,
        headers: Record<string, string>,
        body: Uint8Array | null,
        accept: string,
        maxBytes: number,
        guard: Guard,
    ): Promise<HopResponse> {
        let parsed: URL;
        try {
            parsed = new URL(url);
        } catch {
            throw new FetchRefusedError("URL could not be parsed");
        }
        const host = parsed.hostname.replace(/^\[|\]$/g, "");
        if (parsed.protocol !== "https:") throw new FetchRefusedError(`refusing a non-https URL on ${host || "<no host>"}`);
        if (!host) throw new FetchRefusedError("URL has no host");
        if (auth && !auth.allows(host)) {
            throw new FetchRefusedError(`the credential for '${auth.credential.field}' may not go to ${host}`);
        }
        // Nothing may carry a secret except `auth` — checked BEFORE it is added.
        const headerValues = Object.entries(headers).map(([k, v]) => `${k}:${v}`);
        if (guard.carriesSecret(url, ...headerValues, body)) {
            throw new FetchRefusedError(`refusing a request to ${host} that carries a credential outside auth=`);
        }
        const port = parsed.port ? Number(parsed.port) : 443;
        const addresses = isIP(host) ? [host] : await this.resolve(host);
        if (addresses.length === 0) throw new FetchRefusedError(`${host} did not resolve`);
        // EVERY address must be public: one public and one private would be a coin
        // toss away from the metadata service.
        if (addresses.some((a) => !isPublicAddress(a))) throw new FetchRefusedError(`${host} resolves to a non-public address`);

        const sendHeaders: Record<string, string> = {
            Host: port === 443 ? host : `${host}:${port}`,
            "User-Agent": this.userAgent,
            Accept: accept,
            "Accept-Encoding": "identity",
            ...headers,
        };
        let sendUrl = url;
        if (auth) {
            const pair = auth.header();
            if (pair) sendHeaders[pair[0]] = pair[1];
            const query = auth.query();
            if (query) sendUrl = withParam(url, query[0], query[1]);
        }
        const sendParsed = new URL(sendUrl);
        const path = `${sendParsed.pathname || "/"}${sendParsed.search}`;
        if (body) sendHeaders["Content-Length"] = String(body.byteLength);

        const left = this.remainingMs();
        const timeoutMs = left === null ? this.timeoutMs : Math.max(1000, Math.min(this.timeoutMs, left));
        const started = performance.now();
        let response: HopResponse;
        try {
            response = await this.transport({
                host, address: addresses[0], port, method, path, headers: sendHeaders, body, timeoutMs, maxBytes,
            });
        } catch (err) {
            record(method, url, headers, body, started, { error: err instanceof Error ? err.name : "Error" });
            throw err;
        }
        if (method === "HEAD") response = { ...response, body: new Uint8Array() };
        record(method, url, headers, body, started, { status: response.status, responseHeaders: response.headers, data: response.body });
        return response;
    }
}

/**
 * Record one hop for the Calls tab. `url` is BEFORE `auth` is applied and `headers`
 * are the caller's own, so the credential is never recorded.
 */
function record(
    method: string,
    url: string,
    headers: Record<string, string>,
    body: Uint8Array | null,
    started: number,
    out: { status?: number; responseHeaders?: Record<string, string>; data?: Uint8Array; error?: string },
): void {
    if (!callRecorder.isRecording()) return;
    callRecorder.record({
        kind: "http",
        target: url,
        operation: method,
        request: { headers: callRecorder.headers(headers), body: callRecorder.parseBody(body) },
        response: out.error ? undefined : { headers: callRecorder.headers(out.responseHeaders), body: callRecorder.parseBody(out.data) },
        status: out.status ?? null,
        durationMs: performance.now() - started,
        error: out.error,
    });
}
