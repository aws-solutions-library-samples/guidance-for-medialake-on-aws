/**
 * Fetching a URL this service does not control, without being turned into a proxy
 * into its own network.
 *
 * Every caller-supplied media URL and every provider-returned artifact URL is
 * attacker-influenced: a tenant can paste any link, and a compromised or confused
 * provider can return any link. Fetched naively from a worker, such a URL reaches
 * whatever that worker can — the instance metadata service, a VPC-internal API, a
 * loopback admin port. This module is the one place those fetches go through.
 *
 * ## Rules
 *
 *   - `https:` only, and no credentials in the authority.
 *   - Optional per-call host allowlist (exact names, `.domain` entries, or RegExps;
 *     see {@link isHostAllowed}). Provider result URLs always pass one.
 *   - The host is resolved HERE and every address it resolves to must be public:
 *     private (RFC 1918), loopback, link-local, CGNAT (100.64/10), unique-local
 *     (fc00::/7), multicast, unspecified, reserved/documentation ranges and the
 *     cloud metadata addresses (169.254.169.254, fd00:ec2::254) are refused, for
 *     IPv4, IPv6, and IPv6 forms embedding IPv4 (mapped `::ffff:a.b.c.d`,
 *     compatible, SIIT `::ffff:0:a.b.c.d`, NAT64 `64:ff9b::/96`, 6to4
 *     `2002::/16`); local-use NAT64 `64:ff9b:1::/48` and Teredo `2001::/32` are
 *     refused outright. An IP-literal host is checked the same way.
 *   - Name resolution counts against the same deadline (the uncancellable lookup
 *     is raced against the abort signal).
 *   - The connection is PINNED to the validated address: the request is made with
 *     `node:https` and a `lookup` that only ever returns that address, while TLS
 *     still verifies the certificate against the hostname (SNI). A DNS answer that
 *     changes between the check and the connect (rebinding) therefore cannot swap
 *     the destination.
 *   - Redirects are followed by hand, at most {@link SAFE_FETCH_MAX_REDIRECTS}; every
 *     hop is re-validated (scheme, credentials, allowlist, DNS + address, pin).
 *     Credentials headers are dropped on a cross-origin hop.
 *   - One deadline for the whole operation (every hop AND the body) via an
 *     `AbortSignal`, combined with the caller's own signal when given.
 *   - A byte cap: `Content-Length` is checked before a byte is read, and the
 *     streamed body is counted and cut off at the cap, because the header can be
 *     absent or wrong.
 *   - Optional allowed content types (`image/*`, `audio/mpeg`, ...).
 *
 * Errors are {@link SafeFetchError} with a stable `code` and `retryable`. The URL is
 * never put in an error or log line beyond its hostname: presigned links are bearer
 * credentials, and error messages are stored on job records.
 *
 * ## Scope
 *
 * Untrusted URLs only. Fixed first-party endpoints (provider API base URLs, pricing
 * APIs, AWS service endpoints, presigned URLs this service minted itself for its own
 * assets) keep using `fetch`: they are not attacker-chosen, and some resolve to
 * private addresses on purpose (VPC interface endpoints).
 *
 * ## Test seam
 *
 * {@link _setSafeFetchTestHooks} swaps the transport (to `globalThis.fetch` or a
 * mock) and the resolver, so unit tests never touch the network. Production never
 * calls it; the vitest setup file does.
 *
 */

import { lookup as dnsLookup } from 'node:dns/promises';
import { request as httpsRequest } from 'node:https';
import type { LookupFunction } from 'node:net';
import { isIP } from 'node:net';
import { Readable } from 'node:stream';

// ─── Limits ───────────────────────────────────────────────────────────

/** Redirect hops followed before a link is refused. */
export const SAFE_FETCH_MAX_REDIRECTS = 3;

/** Default whole-operation deadline. */
export const SAFE_FETCH_DEFAULT_TIMEOUT_MS = 60_000;

const REDIRECT_STATUSES: ReadonlySet<number> = new Set([301, 302, 303, 307, 308]);

/** Headers that carry credentials and must not follow a cross-origin redirect. */
const CREDENTIAL_HEADERS = ['authorization', 'cookie', 'proxy-authorization', 'x-api-key', 'xi-api-key'];

// ─── Errors ───────────────────────────────────────────────────────────

export type SafeFetchErrorCode =
    | 'URL_INVALID'
    | 'SCHEME_NOT_ALLOWED'
    | 'CREDENTIALS_IN_URL'
    | 'HOST_NOT_ALLOWED'
    | 'ADDRESS_NOT_ALLOWED'
    | 'DNS_FAILED'
    | 'TOO_MANY_REDIRECTS'
    | 'REDIRECT_WITHOUT_LOCATION'
    | 'TIMEOUT'
    | 'TRANSPORT_FAILED'
    | 'HTTP_STATUS'
    | 'TOO_LARGE'
    | 'CONTENT_TYPE_NOT_ALLOWED';

/** A refused or failed untrusted fetch. Never carries the URL beyond its host. */
export class SafeFetchError extends Error {
    readonly code: SafeFetchErrorCode;
    readonly retryable: boolean;
    readonly host?: string;
    readonly upstreamStatus?: number;

    constructor(
        message: string,
        opts: { code: SafeFetchErrorCode; retryable?: boolean; host?: string; upstreamStatus?: number },
    ) {
        super(message);
        this.name = 'SafeFetchError';
        this.code = opts.code;
        this.retryable = opts.retryable ?? false;
        this.host = opts.host;
        this.upstreamStatus = opts.upstreamStatus;
    }
}

// ─── Address classification ───────────────────────────────────────────

/** Why an address is refused, or null when it is a public unicast address. */
export type BlockedReason =
    | 'metadata'
    | 'unspecified'
    | 'loopback'
    | 'private'
    | 'link-local'
    | 'cgnat'
    | 'unique-local'
    | 'multicast'
    | 'reserved';

function ipv4ToInt(ip: string): number | null {
    const parts = ip.split('.');
    if (parts.length !== 4) return null;
    let n = 0;
    for (const p of parts) {
        if (!/^\d{1,3}$/.test(p)) return null;
        const v = Number(p);
        if (v > 255) return null;
        n = n * 256 + v;
    }
    return n >>> 0;
}

function inV4(n: number, base: string, bits: number): boolean {
    const b = ipv4ToInt(base)!;
    const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
    return (n & mask) >>> 0 === (b & mask) >>> 0;
}

function classifyIpv4(ip: string): BlockedReason | null {
    const n = ipv4ToInt(ip);
    if (n === null) return 'reserved';
    if (n === ipv4ToInt('169.254.169.254')) return 'metadata';
    if (inV4(n, '0.0.0.0', 8)) return 'unspecified';
    if (inV4(n, '127.0.0.0', 8)) return 'loopback';
    if (inV4(n, '10.0.0.0', 8) || inV4(n, '172.16.0.0', 12) || inV4(n, '192.168.0.0', 16)) {
        return 'private';
    }
    if (inV4(n, '169.254.0.0', 16)) return 'link-local';
    if (inV4(n, '100.64.0.0', 10)) return 'cgnat';
    if (inV4(n, '224.0.0.0', 4)) return 'multicast';
    if (
        inV4(n, '192.0.0.0', 24) || // IETF protocol assignments
        inV4(n, '192.0.2.0', 24) || // TEST-NET-1
        inV4(n, '192.88.99.0', 24) || // deprecated 6to4 relay anycast
        inV4(n, '198.18.0.0', 15) || // benchmarking
        inV4(n, '198.51.100.0', 24) || // TEST-NET-2
        inV4(n, '203.0.113.0', 24) || // TEST-NET-3
        inV4(n, '240.0.0.0', 4) // reserved + limited broadcast
    ) {
        return 'reserved';
    }
    return null;
}

/** Expand an IPv6 address to eight 16-bit groups, or null when malformed. */
function parseIpv6(raw: string): number[] | null {
    let ip = raw.replace(/^\[|\]$/g, '');
    const zone = ip.indexOf('%');
    if (zone >= 0) ip = ip.slice(0, zone);
    let tail: number[] = [];
    // An embedded dotted IPv4 suffix (::ffff:1.2.3.4) becomes the last two groups.
    if (ip.includes('.')) {
        const lastColon = ip.lastIndexOf(':');
        if (lastColon < 0) return null;
        const n = ipv4ToInt(ip.slice(lastColon + 1));
        if (n === null) return null;
        tail = [(n >>> 16) & 0xffff, n & 0xffff];
        ip = ip.slice(0, lastColon + 1);
        // "::" + v4 keeps its "::"; "x:" + v4 drops the separator.
        if (!ip.endsWith('::')) ip = ip.slice(0, -1);
    }
    const halves = ip.split('::');
    if (halves.length > 2) return null;
    const parse = (s: string): number[] | null => {
        if (s === '') return [];
        const groups = s.split(':');
        const out: number[] = [];
        for (const g of groups) {
            if (!/^[0-9a-f]{1,4}$/i.test(g)) return null;
            out.push(parseInt(g, 16));
        }
        return out;
    };
    const head = parse(halves[0]);
    const rest = halves.length === 2 ? parse(halves[1]) : [];
    if (head === null || rest === null) return null;
    const known = head.length + rest.length + tail.length;
    if (halves.length === 1) {
        if (known !== 8) return null;
        return [...head, ...tail];
    }
    if (known > 7) return null;
    return [...head, ...new Array<number>(8 - known).fill(0), ...rest, ...tail];
}

function embeddedV4(groups: number[], hi: number, lo: number): string {
    const a = groups[hi];
    const b = groups[lo];
    return `${a >>> 8}.${a & 0xff}.${b >>> 8}.${b & 0xff}`;
}

function classifyIpv6(ip: string): BlockedReason | null {
    const g = parseIpv6(ip);
    if (g === null) return 'reserved';
    const allZeroUpTo = (n: number) => g.slice(0, n).every((x) => x === 0);

    // fd00:ec2::254 — the EC2 metadata service over IPv6.
    if (g[0] === 0xfd00 && g[1] === 0x0ec2 && g.slice(2, 7).every((x) => x === 0) && g[7] === 0x254) {
        return 'metadata';
    }
    if (g.every((x) => x === 0)) return 'unspecified';
    if (allZeroUpTo(7) && g[7] === 1) return 'loopback';
    // IPv4-mapped ::ffff:a.b.c.d and the deprecated IPv4-compatible ::a.b.c.d.
    if (allZeroUpTo(5) && (g[5] === 0xffff || g[5] === 0)) {
        return classifyIpv4(embeddedV4(g, 6, 7)) ?? (g[5] === 0 ? 'reserved' : null);
    }
    // SIIT ::ffff:0:a.b.c.d (RFC 6052 / 2765) carries a translated IPv4 address.
    // Never a legitimate public destination, so blocked even when the embedded
    // address is public; the embedded class is reported when it is more specific.
    if (allZeroUpTo(4) && g[4] === 0xffff && g[5] === 0) {
        return classifyIpv4(embeddedV4(g, 6, 7)) ?? 'reserved';
    }
    // Local-use NAT64 64:ff9b:1::/48 (RFC 8215) routes into an operator's own
    // translator, whose IPv4 side is typically private.
    if (g[0] === 0x64 && g[1] === 0xff9b && g[2] === 0x0001) return 'reserved';
    // Teredo 2001:0::/32 tunnels to an obfuscated IPv4 endpoint; refuse outright.
    if (g[0] === 0x2001 && g[1] === 0x0000) return 'reserved';
    // NAT64 well-known prefix 64:ff9b::/96 reaches the embedded IPv4 address.
    if (g[0] === 0x64 && g[1] === 0xff9b && g.slice(2, 6).every((x) => x === 0)) {
        return classifyIpv4(embeddedV4(g, 6, 7));
    }
    // 6to4 2002:AABB:CCDD::/48 tunnels to AA.BB.CC.DD.
    if (g[0] === 0x2002) {
        const v4 = classifyIpv4(embeddedV4(g, 1, 2));
        if (v4) return v4;
    }
    if ((g[0] & 0xfe00) === 0xfc00) return 'unique-local';
    if ((g[0] & 0xffc0) === 0xfe80) return 'link-local';
    if ((g[0] & 0xffc0) === 0xfec0) return 'reserved'; // deprecated site-local
    if ((g[0] & 0xff00) === 0xff00) return 'multicast';
    if (g[0] === 0x2001 && g[1] === 0x0db8) return 'reserved'; // documentation
    if (g[0] === 0x0100 && g.slice(1, 4).every((x) => x === 0)) return 'reserved'; // discard-only
    return null;
}

/**
 * Why `address` must not be connected to, or null when it is public unicast.
 *
 * Accepts bare and bracketed IPv6. Anything that is not an IP address is reported
 * as `reserved` rather than passed: an unparseable answer is not a safe one.
 */
export function blockedAddressReason(address: string): BlockedReason | null {
    const bare = address.replace(/^\[|\]$/g, '');
    const family = isIP(bare.split('%')[0]);
    if (family === 4) return classifyIpv4(bare);
    if (family === 6) return classifyIpv6(bare);
    return 'reserved';
}

// ─── Host allowlist ───────────────────────────────────────────────────

/** An allowlist entry: an exact host, a `.domain` (domain + subdomains), or a RegExp. */
export type HostRule = string | RegExp;

function normalizeHost(value: string): string {
    return value.trim().toLowerCase().replace(/\.$/, '');
}

/**
 * Whether `hostname` is on the allowlist.
 *
 * `cdn.example.com` admits that host only; `.example.com` admits the bare domain
 * and every subdomain, matched on whole labels (so not `evilexample.com`); a RegExp
 * is tested against the lowercased host. An empty allowlist admits nothing.
 */
export function isHostAllowed(hostname: string, allowedHosts: readonly HostRule[]): boolean {
    const host = normalizeHost(hostname.replace(/^\[|\]$/g, ''));
    if (!host) return false;
    return allowedHosts.some((rule) => {
        if (rule instanceof RegExp) return rule.test(host);
        const entry = normalizeHost(rule);
        if (entry.startsWith('.')) {
            const domain = entry.slice(1);
            return domain.length > 0 && (host === domain || host.endsWith(entry));
        }
        return entry.length > 0 && host === entry;
    });
}

// ─── Transport & resolver (with test seam) ────────────────────────────

/** A resolved, validated address the connection is pinned to. */
export interface PinnedAddress {
    address: string;
    family: 4 | 6;
}

export type Resolver = (hostname: string) => Promise<{ address: string; family: number }[]>;

/**
 * A fetch-like transport. Called with the URL string and an init that always sets
 * `redirect: 'manual'` and `signal`; `pinned` is the validated address.
 */
export type SafeTransport = (
    url: string,
    init: { method: string; headers: Record<string, string>; redirect: 'manual'; signal: AbortSignal },
    pinned: PinnedAddress,
) => Promise<Response>;

const systemResolver: Resolver = (hostname) => dnsLookup(hostname, { all: true, verbatim: true });

/**
 * The production transport: one `node:https` request whose DNS lookup can only
 * return the pinned address. `agent: false` so no pooled socket — possibly to a
 * different address for the same hostname — is reused.
 */
const pinnedHttpsTransport: SafeTransport = (url, init, pinned) =>
    new Promise<Response>((resolve, reject) => {
        const target = new URL(url);
        const hostname = target.hostname.replace(/^\[|\]$/g, '');
        const lookup: LookupFunction = (_host, options, callback) => {
            if ((options as { all?: boolean }).all) {
                (callback as unknown as (e: null, a: { address: string; family: number }[]) => void)(null, [
                    { address: pinned.address, family: pinned.family },
                ]);
            } else {
                callback(null, pinned.address, pinned.family);
            }
        };
        const req = httpsRequest(
            {
                protocol: 'https:',
                hostname,
                port: target.port || 443,
                path: `${target.pathname}${target.search}`,
                method: init.method,
                headers: { ...init.headers, host: target.host, 'accept-encoding': 'identity' },
                servername: isIP(hostname) ? undefined : hostname,
                lookup,
                agent: false,
                signal: init.signal,
            },
            (res) => {
                const headers = new Headers();
                for (let i = 0; i + 1 < res.rawHeaders.length; i += 2) {
                    headers.append(res.rawHeaders[i], res.rawHeaders[i + 1]);
                }
                const status = res.statusCode ?? 502;
                const bodyless = init.method === 'HEAD' || status === 204 || status === 304;
                if (bodyless) res.resume();
                const body = bodyless
                    ? null
                    : (Readable.toWeb(res) as unknown as ReadableStream<Uint8Array>);
                try {
                    resolve(
                        new Response(body, {
                            status: status < 200 ? 502 : status,
                            statusText: res.statusMessage,
                            headers,
                        }),
                    );
                } catch (error) {
                    res.destroy();
                    reject(error);
                }
            },
        );
        req.on('error', reject);
        req.end();
    });

let transportOverride: SafeTransport | null = null;
let resolverOverride: Resolver | null = null;
/**
 * Whether a test installed hooks. Until it has, every injected transport is
 * IGNORED and the pinned transport is used: production never installs hooks, so no
 * code path — an adapter's captured `fetch`, a wrapped `globalThis.fetch`, an
 * explicit `transport` option — can fall back to an unpinned connection.
 */
let testHooksInstalled = false;

/**
 * Visible for testing. `transport: 'global'` sends every request through the
 * CURRENT `globalThis.fetch` (so `vi.stubGlobal('fetch', ...)` works); a function
 * replaces it outright; `null` restores the pinned transport. `resolve` replaces
 * DNS. Production code must never call this.
 */
export function _setSafeFetchTestHooks(hooks: {
    transport?: SafeTransport | 'global' | null;
    resolve?: Resolver | null;
}): void {
    testHooksInstalled = true;
    if (hooks.transport !== undefined) {
        transportOverride =
            hooks.transport === 'global'
                ? (url, init) => globalThis.fetch(url, init)
                : hooks.transport;
    }
    if (hooks.resolve !== undefined) resolverOverride = hooks.resolve;
}

/**
 * A caller's injected fetch, as a transport — or undefined when it is the real one.
 *
 * Adapters keep their own `_setFetchFn` seam for tests. Passing their `fetchFn`
 * through this means a test double is honoured, while production (where `fetchFn`
 * IS `globalThis.fetch`) still gets the pinned transport.
 */
export function injectedTransport(fn: typeof globalThis.fetch): SafeTransport | undefined {
    if (!testHooksInstalled || fn === globalThis.fetch) return undefined;
    return (url, init) => fn(url, init);
}

// ─── Validation of one hop ────────────────────────────────────────────

function parseUrl(raw: string, base?: URL): URL {
    try {
        return base ? new URL(raw, base) : new URL(raw);
    } catch {
        throw new SafeFetchError('The URL is not valid', { code: 'URL_INVALID' });
    }
}

function assertUrlShape(url: URL, allowedHosts: readonly HostRule[] | undefined): void {
    const host = url.hostname;
    if (url.protocol !== 'https:') {
        throw new SafeFetchError(
            `Only https URLs may be fetched (got ${url.protocol.replace(/:$/, '')})`,
            { code: 'SCHEME_NOT_ALLOWED', host },
        );
    }
    if (url.username || url.password) {
        throw new SafeFetchError('URLs carrying credentials may not be fetched', {
            code: 'CREDENTIALS_IN_URL',
            host,
        });
    }
    if (allowedHosts && !isHostAllowed(host, allowedHosts)) {
        throw new SafeFetchError(`The host ${host} is not on the allowlist`, {
            code: 'HOST_NOT_ALLOWED',
            host,
        });
    }
}

/** Resolve the host and require EVERY answer to be public; pin the first. */
async function resolvePinned(url: URL, signal: AbortSignal): Promise<PinnedAddress> {
    const host = url.hostname.replace(/^\[|\]$/g, '');
    const literal = isIP(host);
    let answers: { address: string; family: number }[];
    if (literal) {
        answers = [{ address: host, family: literal }];
    } else {
        try {
            // `dns.lookup` cannot be cancelled, so race it against the deadline: a
            // slow resolver must not stretch the call past `timeoutMs`. The lookup
            // itself finishes in the background and its answer is discarded.
            answers = await raceAbort((resolverOverride ?? systemResolver)(host), signal);
        } catch (error) {
            if (signal.aborted) throw error;
            throw new SafeFetchError(
                `Could not resolve ${url.hostname} (${error instanceof Error ? error.name : 'Error'})`,
                { code: 'DNS_FAILED', retryable: true, host: url.hostname },
            );
        }
    }
    if (answers.length === 0) {
        throw new SafeFetchError(`${url.hostname} did not resolve`, {
            code: 'DNS_FAILED',
            retryable: true,
            host: url.hostname,
        });
    }
    // All of them, not just the first: a name answering one public and one private
    // address is a rebinding setup, whichever the connection would have picked.
    for (const answer of answers) {
        const reason = blockedAddressReason(answer.address);
        if (reason) {
            throw new SafeFetchError(
                `${url.hostname} resolves to a ${reason} address, which may not be fetched`,
                { code: 'ADDRESS_NOT_ALLOWED', host: url.hostname },
            );
        }
    }
    const first = answers[0];
    return { address: first.address, family: first.family === 6 ? 6 : 4 };
}

// ─── safeFetch ────────────────────────────────────────────────────────

export interface SafeFetchOptions {
    /** GET (default) or HEAD. Untrusted URLs are only ever read. */
    method?: 'GET' | 'HEAD';
    /** Request headers. Credential headers are dropped on a cross-origin redirect. */
    headers?: Record<string, string>;
    /** When set, every hop's host must match one rule. */
    allowedHosts?: readonly HostRule[];
    /**
     * When set, the final response's media type must match one entry (`image/png`,
     * or a `type/*` wildcard). A response with no Content-Type is checked as
     * `application/octet-stream`.
     */
    allowedContentTypes?: readonly string[];
    /** Refuse a declared Content-Length above this; the download helpers also count bytes. */
    maxBytes?: number;
    /** Whole-operation deadline (all hops and the body). */
    timeoutMs?: number;
    /** A caller signal combined with the deadline. */
    signal?: AbortSignal;
    /** Redirect hops to follow, 0..{@link SAFE_FETCH_MAX_REDIRECTS}. */
    maxRedirects?: number;
    /**
     * Test seam only; see {@link injectedTransport}. Ignored unless a test installed
     * hooks with {@link _setSafeFetchTestHooks}.
     */
    transport?: SafeTransport;
}

export interface SafeFetchResult {
    /** The final (non-redirect) response. Its body is bound to {@link signal}. */
    response: Response;
    /** The final URL, after redirects. Treat as a credential: never log it. */
    url: URL;
    redirects: number;
    /** The combined deadline/caller signal; pass it on to anything reading the body. */
    signal: AbortSignal;
    timeoutMs: number;
}

/** Reject with the signal's reason as soon as it aborts; otherwise settle with `work`. */
function raceAbort<T>(work: Promise<T>, signal: AbortSignal): Promise<T> {
    if (signal.aborted) return Promise.reject(signal.reason);
    return new Promise<T>((resolve, reject) => {
        const onAbort = () => reject(signal.reason);
        signal.addEventListener('abort', onAbort, { once: true });
        work.then(
            (value) => {
                signal.removeEventListener('abort', onAbort);
                resolve(value);
            },
            (error: unknown) => {
                signal.removeEventListener('abort', onAbort);
                reject(error);
            },
        );
    });
}

function deadlineSignal(timeoutMs: number, caller?: AbortSignal): AbortSignal {
    const timeout = AbortSignal.timeout(timeoutMs);
    return caller ? AbortSignal.any([timeout, caller]) : timeout;
}

function transportError(error: unknown, host: string, signal: AbortSignal, timeoutMs: number): SafeFetchError {
    if (error instanceof SafeFetchError) return error;
    const name = error instanceof Error ? error.name : 'Error';
    const timedOut = signal.aborted || name === 'TimeoutError' || name === 'AbortError';
    return timedOut
        ? new SafeFetchError(`Fetching from ${host} did not finish within ${timeoutMs} ms`, {
              code: 'TIMEOUT',
              retryable: true,
              host,
          })
        : new SafeFetchError(`Fetching from ${host} failed before it completed (${name})`, {
              code: 'TRANSPORT_FAILED',
              retryable: true,
              host,
          });
}

async function discard(response: Response): Promise<void> {
    await response.body?.cancel().catch(() => undefined);
}

function headerOf(response: Response, name: string): string | null {
    const headers = (response as { headers?: { get?: (n: string) => string | null } }).headers;
    return typeof headers?.get === 'function' ? headers.get(name) : null;
}

function statusOf(response: Response): number {
    const status = (response as { status?: number }).status;
    if (typeof status === 'number') return status;
    return (response as { ok?: boolean }).ok ? 200 : 500;
}

/** The declared Content-Length, or null when absent or not a plain integer. */
export function declaredLength(response: Response): number | null {
    const raw = headerOf(response, 'content-length')?.trim();
    return raw && /^\d+$/.test(raw) ? Number(raw) : null;
}

/** Whether `contentType` (parameters ignored) matches one of `allowed`. */
export function isContentTypeAllowed(contentType: string | null, allowed: readonly string[]): boolean {
    const type = (contentType ?? 'application/octet-stream').split(';')[0].trim().toLowerCase();
    return allowed.some((raw) => {
        const entry = raw.trim().toLowerCase();
        if (entry.endsWith('/*')) return type.startsWith(entry.slice(0, -1));
        return type === entry;
    });
}

/**
 * Fetch an untrusted URL under the rules in the module docs.
 *
 * Returns the final response, which may be non-2xx: callers classify statuses
 * their own way. Redirects, scheme, host, address, Content-Length (when `maxBytes`
 * is set) and content type (when `allowedContentTypes` is set) are enforced here.
 *
 * @throws {SafeFetchError}
 */
export async function safeFetch(rawUrl: string, opts: SafeFetchOptions = {}): Promise<SafeFetchResult> {
    const timeoutMs = Math.floor(opts.timeoutMs ?? SAFE_FETCH_DEFAULT_TIMEOUT_MS);
    if (!(timeoutMs > 0)) throw new RangeError('timeoutMs must be at least one millisecond');
    if (opts.maxBytes !== undefined && !(Number.isFinite(opts.maxBytes) && opts.maxBytes >= 0)) {
        throw new RangeError('maxBytes must be a finite, non-negative number of bytes');
    }
    const maxRedirects = Math.min(
        Math.max(0, Math.trunc(opts.maxRedirects ?? SAFE_FETCH_MAX_REDIRECTS)),
        SAFE_FETCH_MAX_REDIRECTS,
    );
    const method = opts.method ?? 'GET';
    const signal = deadlineSignal(timeoutMs, opts.signal);
    const transport = testHooksInstalled
        ? (opts.transport ?? transportOverride ?? pinnedHttpsTransport)
        : pinnedHttpsTransport;

    let url = parseUrl(rawUrl);
    let headers: Record<string, string> = { ...(opts.headers ?? {}) };
    let redirects = 0;

    for (;;) {
        assertUrlShape(url, opts.allowedHosts);
        let pinned: PinnedAddress;
        try {
            pinned = await resolvePinned(url, signal);
        } catch (error) {
            throw transportError(error, url.hostname, signal, timeoutMs);
        }
        if (signal.aborted) throw transportError(signal.reason, url.hostname, signal, timeoutMs);

        let response: Response;
        try {
            response = await transport(url.toString(), { method, headers, redirect: 'manual', signal }, pinned);
        } catch (error) {
            throw transportError(error, url.hostname, signal, timeoutMs);
        }

        const status = statusOf(response);
        if (!REDIRECT_STATUSES.has(status)) {
            if (opts.maxBytes !== undefined) {
                const declared = declaredLength(response);
                if (declared !== null && declared > opts.maxBytes) {
                    await discard(response);
                    throw new SafeFetchError(
                        `The response from ${url.hostname} declares ${declared} bytes, over the ${opts.maxBytes}-byte limit`,
                        { code: 'TOO_LARGE', host: url.hostname, upstreamStatus: status },
                    );
                }
            }
            if (
                opts.allowedContentTypes &&
                status >= 200 &&
                status < 300 &&
                !isContentTypeAllowed(headerOf(response, 'content-type'), opts.allowedContentTypes)
            ) {
                await discard(response);
                const type = (headerOf(response, 'content-type') ?? 'none').split(';')[0].trim();
                throw new SafeFetchError(`The response from ${url.hostname} is ${type}, which is not accepted`, {
                    code: 'CONTENT_TYPE_NOT_ALLOWED',
                    host: url.hostname,
                    upstreamStatus: status,
                });
            }
            return { response, url, redirects, signal, timeoutMs };
        }

        const location = headerOf(response, 'location');
        await discard(response);
        if (redirects >= maxRedirects) {
            throw new SafeFetchError(
                maxRedirects === 0
                    ? `${url.hostname} answered with a redirect, which is not followed`
                    : `The link redirected more than ${maxRedirects} times (last hop on ${url.hostname})`,
                { code: 'TOO_MANY_REDIRECTS', host: url.hostname, upstreamStatus: status },
            );
        }
        if (!location) {
            throw new SafeFetchError(`${url.hostname} answered ${status} without a Location`, {
                code: 'REDIRECT_WITHOUT_LOCATION',
                host: url.hostname,
                upstreamStatus: status,
            });
        }
        // Resolved against the current hop, so a relative Location stays on its host.
        const next = parseUrl(location, url);
        if (next.origin !== url.origin) {
            headers = Object.fromEntries(
                Object.entries(headers).filter(([k]) => !CREDENTIAL_HEADERS.includes(k.toLowerCase())),
            );
        }
        url = next;
        redirects += 1;
    }
}

// ─── Bodies ───────────────────────────────────────────────────────────

/**
 * The response body as chunks, cut off past `maxBytes` and with read failures
 * classified. The reader is cancelled whenever iteration stops, which closes the
 * connection instead of leaving a large body half-read.
 *
 * A test double with no stream body but an `arrayBuffer()` is read whole and then
 * checked, so existing doubles keep working; real responses always stream.
 */
export async function* safeBodyChunks(
    result: Pick<SafeFetchResult, 'response' | 'url' | 'signal' | 'timeoutMs'>,
    maxBytes?: number,
): AsyncGenerator<Uint8Array> {
    const { response, url, signal, timeoutMs } = result;
    const host = url.hostname;
    const tooLarge = () =>
        new SafeFetchError(`The response from ${host} is larger than the ${maxBytes}-byte limit`, {
            code: 'TOO_LARGE',
            host,
        });
    const body = (response as { body?: ReadableStream<Uint8Array> | null }).body;
    if (!body || typeof body.getReader !== 'function') {
        const reader = (response as { arrayBuffer?: () => Promise<ArrayBuffer> }).arrayBuffer;
        if (typeof reader !== 'function') return;
        let buffer: ArrayBuffer;
        try {
            buffer = await reader.call(response);
        } catch (error) {
            throw transportError(error, host, signal, timeoutMs);
        }
        if (maxBytes !== undefined && buffer.byteLength > maxBytes) throw tooLarge();
        if (buffer.byteLength > 0) yield new Uint8Array(buffer);
        return;
    }
    const reader = body.getReader();
    let total = 0;
    try {
        for (;;) {
            let next: ReadableStreamReadResult<Uint8Array>;
            try {
                next = await reader.read();
            } catch (error) {
                throw transportError(error, host, signal, timeoutMs);
            }
            if (next.done) return;
            total += next.value.byteLength;
            if (maxBytes !== undefined && total > maxBytes) throw tooLarge();
            yield next.value;
        }
    } finally {
        await reader.cancel().catch(() => undefined);
    }
}

export interface SafeDownloadResult {
    bytes: Buffer;
    contentType: string | null;
    /** Host of the final URL — the most that may be reported. */
    host: string;
    redirects: number;
}

/**
 * Download an untrusted URL into memory, under the module's rules and `maxBytes`.
 *
 * A non-2xx final response is a {@link SafeFetchError} `HTTP_STATUS` with
 * `upstreamStatus`; 5xx and 429 are retryable.
 */
export async function safeDownload(
    rawUrl: string,
    opts: SafeFetchOptions & { maxBytes: number },
): Promise<SafeDownloadResult> {
    const result = await safeFetch(rawUrl, opts);
    const status = statusOf(result.response);
    if (status < 200 || status >= 300) {
        await discard(result.response);
        throw new SafeFetchError(`${result.url.hostname} answered ${status}`, {
            code: 'HTTP_STATUS',
            retryable: status >= 500 || status === 429,
            host: result.url.hostname,
            upstreamStatus: status,
        });
    }
    const chunks: Uint8Array[] = [];
    for await (const chunk of safeBodyChunks(result, opts.maxBytes)) chunks.push(chunk);
    return {
        bytes: Buffer.concat(chunks),
        contentType: headerOf(result.response, 'content-type'),
        host: result.url.hostname,
        redirects: result.redirects,
    };
}

// ─── Shared limits for caller-supplied media ──────────────────────────

/** Largest caller-supplied input image read into memory (generation sources, references). */
export const UNTRUSTED_IMAGE_MAX_BYTES = 50 * 1024 * 1024;

/**
 * Media types accepted for a caller-supplied image. Generic binary is included
 * because S3 serves objects uploaded without a ContentType as `binary/octet-stream`.
 */
export const UNTRUSTED_IMAGE_CONTENT_TYPES: readonly string[] = [
    'image/*',
    'application/octet-stream',
    'binary/octet-stream',
];

/** Whole-download deadline for one caller-supplied media URL. */
export const UNTRUSTED_MEDIA_TIMEOUT_MS = 60_000;
