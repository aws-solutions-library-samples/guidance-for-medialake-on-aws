/**
 * Secrets, credentials, redaction and `external_http` in the JS middleware —
 * ports of the Python node-credentials modules. Every refusal the Python suite
 * pins is pinned here too: a security policy that holds in one runtime and not
 * the other holds in neither.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test credentials.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

import { installHarness, makeEvent, uriFor, INSTANCE_ID } from "./harness.mjs";

const { nodeHandler } = await import("./index.ts");
const redaction = await import("./redaction.ts");
const secrets = await import("./secrets.ts");
const creds = await import("./credentials.ts");
const ext = await import("./external_http.ts");

const NODE_PREFIX = `nodes/${INSTANCE_ID}/`;
const KEY = "sk-live-abc123XYZ";
const ARN = "arn:aws:secretsmanager:us-east-1:111111111111:secret:europeana-abc";

let h;
beforeEach(() => {
    h = installHarness();
    secrets.clearSecretCache();
    creds.clearCredentialCache();
});
afterEach(() => {
    h.restore();
    secrets.setSecretFetcher(undefined);
    redaction.deactivate();
    delete process.env.ML_NODE_INTEGRATIONS;
    delete process.env.NODE_SECRET_CACHE_TTL_SECONDS;
});

function captureStdout() {
    const lines = [];
    const original = process.stdout.write;
    process.stdout.write = function (chunk, ...rest) {
        lines.push(String(chunk));
        return original.call(process.stdout, chunk, ...rest);
    };
    return { text: () => lines.join(""), restore: () => (process.stdout.write = original) };
}

// ---------------------------------------------------------------------------
// Redactor
// ---------------------------------------------------------------------------

describe("Redactor", () => {
    it("scrubs the raw, JSON-escaped and URL-encoded forms", () => {
        const red = new redaction.Redactor();
        const secret = 'p@ss w/"q"!*';
        red.register(secret, { label: "field" });
        for (const form of [
            secret,
            JSON.stringify(secret).slice(1, -1),
            redaction.pythonQuote(secret),
            redaction.pythonQuotePlus(secret),
            encodeURIComponent(secret),
        ]) {
            assert.equal(red.scrub(`x${form}y`), "x[REDACTED:field]y", form);
        }
    });

    it("quote forms match Python's urllib.parse exactly", () => {
        assert.equal(redaction.pythonQuote("a b!*'()~/"), "a%20b%21%2A%27%28%29~%2F");
        assert.equal(redaction.pythonQuotePlus("a b"), "a+b");
    });

    it("refuses a value shorter than the minimum", () => {
        assert.throws(() => new redaction.Redactor().register("abc", { label: "f" }), /shorter than 6/);
    });

    it("registers every string leaf of a JSON secret", () => {
        const red = new redaction.Redactor();
        red.register(JSON.stringify({ apiKey: "leafsecret1", nested: ["leafsecret2"] }), { label: "f" });
        assert.equal(red.scrub("leafsecret1 leafsecret2"), "[REDACTED:f] [REDACTED:f]");
    });

    it("finds a secret in bytes", () => {
        const red = new redaction.Redactor();
        red.register(KEY, { label: "f" });
        assert.equal(red.contains(new TextEncoder().encode(`{"k":"${KEY}"}`)), true);
        assert.equal(red.contains(new TextEncoder().encode("{}")), false);
    });

    it("scrubbedError keeps the name and drops a cause that carried the value", () => {
        const red = redaction.activate();
        red.register(KEY, { label: "f" });
        const original = Object.assign(new Error(`GET https://x/?api_key=${KEY}`), { name: "NodeTransientError" });
        const clean = redaction.scrubbedError(original);
        assert.equal(clean.name, "NodeTransientError");
        assert.equal(clean.message.includes(KEY), false);
        assert.equal(clean.stack.includes(KEY), false);
        assert.equal(clean.cause, undefined);
        assert.equal(redaction.scrubbedError(new Error("clean")).message, "clean");
    });
});

// ---------------------------------------------------------------------------
// {{secrets.*}} through the wrapper
// ---------------------------------------------------------------------------

describe("{{secrets.*}}", () => {
    it("resolves into config, persists it in reference form, and scrubs every sink", async () => {
        secrets.setSecretFetcher(async (name) => (name === "tmdb" ? KEY : undefined));
        const cap = captureStdout();
        let seen;
        try {
            const handler = nodeHandler(async (ctx) => {
                seen = ctx.config.token;
                ctx.logger.info(`calling with ${ctx.config.token}`);
                console.log(`console ${ctx.config.token}`);
                throw new Error(`provider said no to ${ctx.config.token}`);
            });
            await assert.rejects(handler(makeEvent({ config: { token: "{{secrets.tmdb}}", label: "k={{secrets.tmdb}}" } })), (err) => {
                assert.equal(err.message.includes(KEY), false, "thrown error is scrubbed");
                return true;
            });
        } finally {
            cap.restore();
        }
        assert.equal(seen, KEY);
        const docs = h.written();
        assert.deepEqual(docs[uriFor(`${NODE_PREFIX}resolved-config.json`)].value, {
            token: "secret://tmdb",
            label: "k=secret://tmdb",
        });
        const errorDoc = JSON.stringify(docs[uriFor(`${NODE_PREFIX}error.json`)].value);
        assert.equal(errorDoc.includes(KEY), false, "error.json is scrubbed");
        assert.equal(JSON.stringify(h.events).includes(KEY), false, "events are scrubbed");
        assert.equal(cap.text().includes(KEY), false, "logs and console are scrubbed");
        assert.match(cap.text(), /\[REDACTED:secret:\/\/tmdb\]/);
    });

    it("a node writing its own secret into its output is refused (NodeContractError)", async () => {
        secrets.setSecretFetcher(async () => KEY);
        const handler = nodeHandler(async (ctx) => ({ leaked: ctx.config.token }));
        await assert.rejects(handler(makeEvent({ config: { token: "{{secrets.tmdb}}" } })), (err) => err.name === "NodeContractError");
        assert.equal(h.written()[uriFor(`${NODE_PREFIX}output.json`)], undefined);
    });

    it("a missing secret fails NodeCredentialError with error.json", async () => {
        secrets.setSecretFetcher(async () => {
            throw Object.assign(new Error("not found"), { name: "ResourceNotFoundException", $metadata: {} });
        });
        await assert.rejects(nodeHandler(async () => ({}))(makeEvent({ config: { t: "{{secrets.gone}}" } })), (err) => {
            assert.equal(err.name, "NodeCredentialError");
            assert.match(err.message, /Failed to resolve secret 'gone'/);
            return true;
        });
        assert.equal(h.written()[uriFor(`${NODE_PREFIX}error.json`)].value.class, "NodeCredentialError");
    });

    it("a throttled lookup stays retryable", async () => {
        secrets.setSecretFetcher(async () => {
            throw Object.assign(new Error("slow down"), { name: "ThrottlingException", $metadata: { httpStatusCode: 400 } });
        });
        await assert.rejects(nodeHandler(async () => ({}))(makeEvent({ config: { t: "{{secrets.x}}" } })), (err) => err.name === "NodeThrottledError");
    });

    it("values are cached per warm container; TTL 0 disables", async () => {
        let calls = 0;
        const fetcher = async () => {
            calls += 1;
            return KEY;
        };
        await secrets.resolveSecrets({ a: "{{secrets.x}}", b: "{{secrets.x}}" }, { fetcher });
        await secrets.resolveSecrets({ a: "{{secrets.x}}" }, { fetcher });
        assert.equal(calls, 1);
        secrets.clearSecretCache();
        process.env.NODE_SECRET_CACHE_TTL_SECONDS = "0";
        await secrets.resolveSecrets({ a: "{{secrets.x}}" }, { fetcher });
        await secrets.resolveSecrets({ a: "{{secrets.x}}" }, { fetcher });
        assert.equal(calls, 3);
    });

    it("a cache hit still records the redaction", async () => {
        await secrets.resolveSecrets({ a: "{{secrets.x}}" }, { fetcher: async () => KEY });
        const recorded = {};
        await secrets.resolveSecrets({ a: "{{secrets.x}}" }, { fetcher: async () => assert.fail("cached"), recordRedactions: recorded });
        assert.deepEqual(recorded, { [KEY]: "secret://x" });
    });

    it("the placeholder grammar matches Python", async () => {
        const { readFileSync } = await import("node:fs");
        const py = readFileSync(
            fileURLToPath(new URL("../../../node-middleware-python/python/medialake_node_core/secrets.py", import.meta.url)),
            "utf8",
        );
        const m = /_SECRET_PLACEHOLDER_RE = re\.compile\(r"((?:[^"\\]|\\.)*)"\)/.exec(py);
        assert.equal(secrets.SECRET_PLACEHOLDER_RE.source, m[1]);
    });
});

// ---------------------------------------------------------------------------
// Credentials
// ---------------------------------------------------------------------------

const binding = (overrides = {}) =>
    JSON.stringify({
        europeanaIntegration: {
            integrationId: "int-1",
            secretArn: ARN,
            authMethod: "api_key",
            provider: "europeana",
            hosts: ["api.europeana.eu"],
            ...overrides,
        },
    });

describe("CredentialStore", () => {
    const store = (fetcher, env = { ML_NODE_INTEGRATIONS: binding() }) =>
        new creds.CredentialStore({ env, fetcher, sleep: async () => {} });

    it("an unbound field is null; require() explains how to bind it", async () => {
        const s = store(async () => assert.fail("no fetch"), {});
        assert.equal(await s.optional("europeanaIntegration"), null);
        await assert.rejects(s.require("europeanaIntegration"), (err) => err.name === "NodeCredentialError" && /not configured/.test(err.message));
    });

    it("a malformed binding is an error, not 'unbound'", async () => {
        const s = store(async () => KEY, { ML_NODE_INTEGRATIONS: "{not json" });
        await assert.rejects(s.optional("x"), /malformed/);
    });

    it("parses the Integration Service shapes", async () => {
        const json = store(async () => ({ SecretString: JSON.stringify({ apiKey: KEY }), VersionId: "v1" }));
        assert.equal((await json.require("europeanaIntegration")).secret, KEY);
        creds.clearCredentialCache();
        const bare = store(async () => ({ SecretString: KEY, VersionId: "v1" }));
        assert.equal((await bare.require("europeanaIntegration")).secret, KEY);
        creds.clearCredentialCache();
        const basic = store(
            async () => ({ SecretString: JSON.stringify({ username: "user1", password: KEY }), VersionId: "v1" }),
            { ML_NODE_INTEGRATIONS: binding({ authMethod: "basic_auth" }) },
        );
        const cred = await basic.require("europeanaIntegration");
        assert.equal(cred.username, "user1");
        assert.equal(cred.asBasic().header()[1], `Basic ${Buffer.from(`user1:${KEY}`).toString("base64")}`);
    });

    it("refuses a value too short to scrub, and an unsupported auth method", async () => {
        await assert.rejects(store(async () => ({ SecretString: "abc" })).require("europeanaIntegration"), /shorter than 6/);
        creds.clearCredentialCache();
        await assert.rejects(
            store(async () => ({ SecretString: KEY }), { ML_NODE_INTEGRATIONS: binding({ authMethod: "oauth2" }) }).require("europeanaIntegration"),
            /not support/,
        );
    });

    it("retries AccessDenied (IAM propagation) then succeeds", async () => {
        let attempt = 0;
        const s = store(async () => {
            attempt += 1;
            if (attempt < 3) throw Object.assign(new Error("denied"), { name: "AccessDeniedException" });
            return { SecretString: KEY, VersionId: "v1" };
        });
        assert.equal((await s.require("europeanaIntegration")).secret, KEY);
        assert.equal(attempt, 3);
    });

    it("a lasting AccessDenied says to redeploy, and never carries the cause", async () => {
        const s = store(async () => {
            throw Object.assign(new Error(`denied for ${ARN}`), { name: "AccessDeniedException" });
        });
        await assert.rejects(s.require("europeanaIntegration"), (err) => {
            assert.equal(err.name, "NodeCredentialError");
            assert.match(err.message, /redeploying/);
            assert.equal(err.cause, undefined);
            return true;
        });
    });

    it("registers the value for redaction on read, cache hit included, and reports usage", async () => {
        const red = redaction.activate();
        const s = store(async () => ({ SecretString: KEY, VersionId: "v1" }));
        await s.require("europeanaIntegration");
        assert.equal(red.scrub(KEY), "[REDACTED:europeanaIntegration]");
        redaction.deactivate();
        const red2 = redaction.activate();
        const s2 = store(async () => assert.fail("cached"));
        await s2.require("europeanaIntegration");
        assert.equal(red2.scrub(KEY), "[REDACTED:europeanaIntegration]");
        assert.deepEqual(s2.used, [{ field: "europeanaIntegration", integration_id: "int-1", version_id: "v1" }]);
    });

    it("a Credential never prints or serialises its value", async () => {
        const cred = await store(async () => ({ SecretString: KEY, VersionId: "v1" })).require("europeanaIntegration");
        assert.equal(String(cred).includes(KEY), false);
        const { inspect } = await import("node:util");
        assert.equal(inspect(cred).includes(KEY), false);
        assert.throws(() => JSON.stringify({ cred }), /cannot be serialised/);
    });

    it("refresh reports a rotated version", async () => {
        let version = "v1";
        const s = store(async () => ({ SecretString: `${KEY}-${version}`, VersionId: version }));
        const first = await s.require("europeanaIntegration");
        assert.equal(await s.refresh(first), null);
        version = "v2";
        const fresh = await s.refresh(first);
        assert.equal(fresh.versionId, "v2");
        assert.equal(s.latest(first), fresh);
    });
});

// ---------------------------------------------------------------------------
// external_http
// ---------------------------------------------------------------------------

/** A scripted transport: each call pops a response (or a function of the request). */
function scripted(responses) {
    const sent = [];
    const transport = async (req) => {
        sent.push(req);
        const next = responses.shift();
        if (next === undefined) throw new Error("no scripted response left");
        const r = typeof next === "function" ? next(req) : next;
        if (r instanceof Error) throw r;
        return { status: r.status ?? 200, headers: r.headers ?? {}, body: new TextEncoder().encode(r.body ?? "") };
    };
    return { sent, transport };
}

const publicResolver = async () => ["93.184.216.34"];

function client(transport, extra = {}) {
    return new ext.ExternalHttp({ resolver: publicResolver, transport, sleep: async () => {}, ...extra });
}

async function credential(hosts = ["api.europeana.eu"]) {
    const s = new creds.CredentialStore({
        env: { ML_NODE_INTEGRATIONS: binding({ hosts }) },
        fetcher: async () => ({ SecretString: KEY, VersionId: "v1" }),
    });
    return { store: s, cred: await s.require("europeanaIntegration") };
}

describe("isPublicAddress", () => {
    const refused = [
        "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
        "0.0.0.0", "224.0.0.1", "240.0.0.1", "198.18.0.1", "192.0.2.1",
        "::1", "::", "fd00::1", "fe80::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
        "64:ff9b::a00:1", "2002:a00:1::", "2001:db8::1", "not-an-ip",
    ];
    const allowed = ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"];
    for (const a of refused) it(`refuses ${a}`, () => assert.equal(ext.isPublicAddress(a), false));
    for (const a of allowed) it(`allows ${a}`, () => assert.equal(ext.isPublicAddress(a), true));

    it("never allows an address Python refuses", (t) => {
        const python = process.env.MEDIALAKE_PARITY_PYTHON ?? "python3";
        const core = fileURLToPath(new URL("../../../node-middleware-python/python", import.meta.url));
        const all = [...refused, ...allowed, "192.88.99.1", "2001:0:0::1"];
        const run = spawnSync(
            python,
            ["-c", "import json,sys; from medialake_node_core.external_http import is_public_address as f; print(json.dumps({a: f(a) for a in json.loads(sys.argv[1])}))", JSON.stringify(all)],
            { env: { ...process.env, PYTHONPATH: core }, encoding: "utf8" },
        );
        if (run.status !== 0) {
            // CI sets MEDIALAKE_PARITY_REQUIRED (scripts/ci/layer-tests.sh): there a
            // Python that cannot run the check is a failure, not a silent skip.
            const why = `python cannot run the parity check (${python}): ${(run.stderr || String(run.error ?? "")).trim().split("\n").pop()}`;
            if (process.env.MEDIALAKE_PARITY_REQUIRED) assert.fail(why);
            t.skip(why);
            return;
        }
        const pyAnswers = JSON.parse(run.stdout);
        for (const a of all) {
            if (!pyAnswers[a]) assert.equal(ext.isPublicAddress(a), false, `${a}: Python refuses, JS must too`);
        }
    });
});

describe("ExternalHttp — fetch policy", () => {
    it("refuses plain http", async () => {
        await assert.rejects(client(scripted([]).transport).get("http://example.com/"), (e) => e.name === "FetchRefusedError");
    });

    it("refuses a name that resolves to any non-public address", async () => {
        const c = new ext.ExternalHttp({ resolver: async () => ["93.184.216.34", "10.0.0.5"], transport: scripted([]).transport });
        await assert.rejects(c.get("https://example.com/"), /non-public address/);
    });

    it("refuses a literal private IP and the metadata service", async () => {
        await assert.rejects(client(scripted([]).transport).get("https://169.254.169.254/latest/meta-data/"), /non-public/);
        await assert.rejects(client(scripted([]).transport).get("https://[::1]/"), /non-public/);
    });

    it("connects to the address that was checked (no re-resolution)", async () => {
        const { sent, transport } = scripted([{ status: 200, body: "ok" }]);
        await client(transport).get("https://example.com/x");
        assert.equal(sent[0].address, "93.184.216.34");
        assert.equal(sent[0].host, "example.com");
        assert.equal(sent[0].headers["Accept-Encoding"], "identity");
    });

    it("re-checks every redirect hop and caps the chain", async () => {
        let n = 0;
        const c = new ext.ExternalHttp({
            resolver: async (host) => (host === "evil.example" ? ["127.0.0.1"] : ["93.184.216.34"]),
            transport: scripted([{ status: 302, headers: { location: "https://evil.example/" } }]).transport,
        });
        await assert.rejects(c.get("https://example.com/"), /non-public/);
        const loop = scripted(Array.from({ length: 6 }, () => () => ({ status: 302, headers: { location: `https://example.com/${n++}` } })));
        await assert.rejects(client(loop.transport).get("https://example.com/"), /more than 4 redirects/);
    });

    it("retries 429 honouring Retry-After, but never retries a POST on 5xx", async () => {
        const sleeps = [];
        const { transport } = scripted([{ status: 429, headers: { "retry-after": "3" } }, { status: 200, body: "ok" }]);
        const r = await client(transport, { sleep: async (ms) => sleeps.push(ms) }).get("https://example.com/");
        assert.equal(r.status, 200);
        assert.deepEqual(sleeps, [3000]);
        const post = scripted([{ status: 503 }]);
        const res = await client(post.transport).postJson("https://example.com/", { a: 1 });
        assert.equal(res.status, 503);
        assert.equal(post.sent.length, 1);
    });

    it("exhausted retries throw TransientFetchError carrying the status", async () => {
        const { transport } = scripted([{ status: 503 }, { status: 503 }, { status: 503 }]);
        await assert.rejects(client(transport).get("https://example.com/"), (e) => e.name === "TransientFetchError" && e.status === 503);
    });

    it("an exhausted deadline refuses to start a call", async () => {
        const c = client(scripted([]).transport, { deadline: Date.now() - 1 });
        await assert.rejects(c.get("https://example.com/"), /time budget exhausted/);
    });

    it("returns non-2xx rather than throwing", async () => {
        const r = await client(scripted([{ status: 404 }]).transport).get("https://example.com/");
        assert.equal(r.status, 404);
        assert.equal(r.ok, false);
    });
});

describe("ExternalHttp — credentials", () => {
    it("refuses a credential to a host its field does not declare", async () => {
        const { cred } = await credential();
        await assert.rejects(client(scripted([]).transport).get("https://evil.example/", { auth: cred.asHeader("X-Api-Key") }), /may not be sent to evil.example/);
    });

    it("sends a header credential to the declared host only", async () => {
        const { cred } = await credential();
        const { sent, transport } = scripted([{ status: 200 }]);
        await client(transport).get("https://api.europeana.eu/record", { auth: cred.asHeader("X-Api-Key") });
        assert.equal(sent[0].headers["X-Api-Key"], KEY);
    });

    it("drops the credential on a cross-origin redirect", async () => {
        const { cred } = await credential(["api.europeana.eu"]);
        const { sent, transport } = scripted([
            { status: 302, headers: { location: "https://cdn.example/file" } },
            { status: 200 },
        ]);
        await client(transport).get("https://api.europeana.eu/x", { auth: cred.asHeader("X-Api-Key") });
        assert.equal(sent[1].host, "cdn.example");
        assert.equal(sent[1].headers["X-Api-Key"], undefined);
    });

    it("a query-string key is added per hop and stripped from the response URL", async () => {
        const { cred } = await credential();
        const { sent, transport } = scripted([{ status: 200 }]);
        const r = await client(transport).get("https://api.europeana.eu/search?q=x", { auth: cred.asQuery("wskey") });
        assert.match(sent[0].path, new RegExp(`wskey=${KEY}`));
        assert.equal(r.url.includes(KEY), false);
        assert.equal(r.url, "https://api.europeana.eu/search?q=x");
    });

    it("refuses a secret smuggled in headers, params or body instead of auth", async () => {
        const red = redaction.activate();
        const { cred } = await credential();
        void cred;
        assert.equal(red.active, true);
        const c = client(scripted([]).transport);
        await assert.rejects(c.get("https://api.europeana.eu/", { headers: { "X-Api-Key": KEY } }), /outside auth=/);
        await assert.rejects(c.get("https://api.europeana.eu/", { params: { key: KEY } }), /outside auth=/);
        await assert.rejects(c.postJson("https://api.europeana.eu/", { key: KEY }), /outside auth=/);
    });

    it("retries once with a rotated key after a 401", async () => {
        let version = "v1";
        const s = new creds.CredentialStore({
            env: { ML_NODE_INTEGRATIONS: binding() },
            fetcher: async () => ({ SecretString: `${KEY}-${version}`, VersionId: version }),
        });
        const cred = await s.require("europeanaIntegration");
        version = "v2";
        const { sent, transport } = scripted([{ status: 401 }, { status: 200 }]);
        const r = await client(transport, { credentials: s }).get("https://api.europeana.eu/", { auth: cred.asHeader("X-Api-Key") });
        assert.equal(r.status, 200);
        assert.equal(sent[1].headers["X-Api-Key"], `${KEY}-v2`);
    });

    it("a 401 with no rotation is returned for the node to report", async () => {
        const { store, cred } = await credential();
        const { sent, transport } = scripted([{ status: 401 }]);
        const r = await client(transport, { credentials: store }).get("https://api.europeana.eu/", { auth: cred.asHeader("X-Api-Key") });
        assert.equal(r.status, 401);
        assert.equal(sent.length, 1);
    });
});

describe("credentials through the wrapper", () => {
    it("ctx.credentials reads the binding; NodeRunCompleted reports integrations_used without values", async () => {
        process.env.ML_NODE_INTEGRATIONS = binding();
        const handler = nodeHandler(async (ctx) => {
            ctx.credentials = new creds.CredentialStore({ fetcher: async () => ({ SecretString: KEY, VersionId: "v9" }) });
            const cred = await ctx.credentials.require("europeanaIntegration");
            ctx.logger.info(`key is ${cred.secret}`);
            return {};
        });
        const cap = captureStdout();
        try {
            await handler(makeEvent());
        } finally {
            cap.restore();
        }
        const completed = h.detailOf("NodeRunCompleted");
        assert.deepEqual(completed.integrations_used, [{ field: "europeanaIntegration", integration_id: "int-1", version_id: "v9" }]);
        assert.equal(JSON.stringify(completed).includes(KEY), false);
        assert.equal(cap.text().includes(KEY), false);
    });
});

describe("Redactor — byte scanning and stream ownership", () => {
    it("finds a secret inside a subarray view without copying the buffer", () => {
        const red = new redaction.Redactor();
        red.register(KEY, { label: "f" });
        const backing = new TextEncoder().encode(`xxxx${KEY}yyyy`);
        assert.equal(red.contains(backing.subarray(4, 4 + KEY.length)), true);
        assert.equal(red.contains(backing.subarray(0, 4)), false, "only the view's bytes are searched");
        // A non-ASCII secret is matched by its UTF-8 encoding.
        const unicode = "clé-secrète-ünï";
        red.register(unicode, { label: "u" });
        assert.equal(red.contains(new TextEncoder().encode(`a${unicode}b`)), true);
    });

    it("a large buffer is scanned without growing memory by its size", () => {
        const red = new redaction.Redactor();
        red.register(KEY, { label: "f" });
        const big = new Uint8Array(64 * 1024 * 1024);
        const before = process.memoryUsage().external + process.memoryUsage().arrayBuffers;
        assert.equal(red.contains(big), false);
        const after = process.memoryUsage().external + process.memoryUsage().arrayBuffers;
        assert.ok(after - before < 16 * 1024 * 1024, `grew by ${after - before} bytes`);
    });

    it("deactivate leaves a stream writer that something else installed since", () => {
        redaction.activate();
        const replacement = function (...args) {
            return true;
        };
        const saved = process.stdout.write;
        process.stdout.write = replacement;
        redaction.deactivate();
        assert.equal(process.stdout.write, replacement);
        process.stdout.write = saved;
    });
});

describe("a handler still running after the timeout guard stays scrubbed", () => {
    it("its late log lines are scrubbed, and so are later invocations' lines", async () => {
        const LATE = "sk-live-LATE12345";
        secrets.setSecretFetcher(async () => LATE);
        // Pass-through capture: the test runner reports results over stdout, so a
        // capture that swallows output silently drops other tests' results.
        const cap = captureStdout();
        let release;
        const lateDone = new Promise((r) => (release = r));
        try {
            const slow = nodeHandler(async (ctx) => {
                await new Promise((r) => setTimeout(r, 1300));
                ctx.logger.info(`late ${ctx.config.token}`);
                console.log(`late console ${ctx.config.token}`);
                release();
                return {};
            });
            await assert.rejects(
                slow(makeEvent({ config: { token: "{{secrets.k}}" } }), { getRemainingTimeInMillis: () => 6000 }),
                (err) => err.name === "NodeTimeoutError",
            );
            // The next invocation starts while the abandoned handler is still running.
            secrets.setSecretFetcher(async () => "sk-live-OTHER9876");
            secrets.clearSecretCache();
            await nodeHandler(async () => {
                await lateDone;
                return {};
            })(makeEvent({ config: { token: "{{secrets.other}}" } }));
        } finally {
            cap.restore();
            redaction._resetAbandonedForTests();
        }
        assert.equal(cap.text().includes(LATE), false, "the abandoned handler leaked its secret");
        assert.ok(cap.text().includes("late [REDACTED:secret://k]"));
    });
});

describe("the external HTTP transport and IP-literal hosts", () => {
    it("sends no SNI for an IP literal, so Node raises no DEP0123 warning", () => {
        // Deprecation warnings fire once per process, so check in a fresh one.
        const script = `
            import net from "node:net";
            const { _defaultTransportForTests: transport } = await import(${JSON.stringify(new URL("./external_http.ts", import.meta.url).href)});
            const srv = net.createServer((s) => setTimeout(() => s.destroy(), 20)).listen(0, "127.0.0.1");
            await new Promise((r) => srv.once("listening", r));
            const warnings = [];
            process.on("warning", (w) => warnings.push(w.code));
            await transport({ host: "93.184.216.34", address: "127.0.0.1", port: srv.address().port, method: "GET",
                path: "/", headers: {}, body: null, timeoutMs: 2000, maxBytes: 1024 }).catch(() => {});
            await new Promise((r) => setTimeout(r, 50));
            srv.close();
            console.log(JSON.stringify(warnings));
        `;
        const out = execFileSync(process.execPath, ["--experimental-strip-types", "--no-warnings=ExperimentalWarning", "--input-type=module", "-e", script], { encoding: "utf8" });
        assert.deepEqual(JSON.parse(out.trim().split("\n").pop()), []);
    });
});

describe("a handler the timeout guard ended cannot write", () => {
    it("ctx.signal aborts, and its late S3 writes are refused while the middleware's succeed", { timeout: 15000 }, async () => {
        let lateWrite;
        let signalState;
        let release;
        const done = new Promise((r) => (release = r));
        const slow = nodeHandler(async (ctx) => {
            try {
                await new Promise((r) => setTimeout(r, 1300));
                signalState = { aborted: ctx.signal?.aborted, reason: ctx.signal?.reason?.name };
                lateWrite = await ctx.s3
                    .putBytes(ctx.s3.nodeArtifactUri(ctx.instance_id, "late.bin"), new Uint8Array([1]), "application/octet-stream")
                    .then(() => "written", (err) => err.name);
            } finally {
                release();
            }
            return {};
        });
        try {
            await assert.rejects(
                slow(makeEvent(), { getRemainingTimeInMillis: () => 6000 }),
                (err) => err.name === "NodeTimeoutError",
            );
            await done;
        } finally {
            redaction._resetAbandonedForTests();
        }
        assert.deepEqual(signalState, { aborted: true, reason: "NodeTimeoutError" });
        assert.equal(lateWrite, "HandlerAbandonedError");
        const keys = Object.keys(h.written());
        assert.equal(keys.some((k) => k.endsWith("late.bin")), false, "the abandoned handler wrote to S3");
        assert.ok(keys.some((k) => k.endsWith(`${NODE_PREFIX}error.json`)), "the middleware's error.json must still be written");
    });

    it("a handler that finishes in time writes normally and its signal never aborts", async () => {
        let aborted;
        await nodeHandler(async (ctx) => {
            await ctx.s3.putBytes(ctx.s3.nodeArtifactUri(ctx.instance_id, "ok.bin"), new Uint8Array([1]), "application/octet-stream");
            aborted = ctx.signal.aborted;
            return {};
        })(makeEvent(), { getRemainingTimeInMillis: () => 60000 });
        assert.equal(aborted, false);
        assert.ok(Object.keys(h.written()).some((k) => k.endsWith("ok.bin")));
    });
});
