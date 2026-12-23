/**
 * Shared SigV4-signed HTTP helper for Media Lake node-middleware service clients.
 *
 * Mirrors the signing approach that was inlined in ModelsClient:
 * - Same AWS SDK modules (@smithy/signature-v4, @smithy/protocol-http,
 *   @aws-crypto/sha256-js, @aws-sdk/credential-provider-node)
 * - Same service/region defaults (execute-api / AWS_REGION / us-east-1)
 * - Same unsigned fallback when the signer can't be imported (test-friendly)
 * - Injectable fetchFn for unit-testing without real HTTP
 */

import { callerProofHeaders } from "./caller_proof.ts";
import { currentExecutionId, currentLogger } from "./run_context.ts";
import { headers as recordHeaders, isRecording, parseBody, record } from "./call_recorder.ts";
import { IDENTITY_PROOF_HEADER, audienceForUrl, mintIdentityProof } from "./identity_proof.ts";

export interface SignedFetchOptions {
    /**
     * How the call is labelled in the step's recorded calls (`calls.json`).
     * Defaults to `"http"`; ModelsClient passes `"models"`.
     */
    recordKind?: string;
    /** Injectable transport for tests; defaults to globalThis.fetch. */
    fetchFn?: typeof fetch;
    /** AWS region. Defaults to process.env.AWS_REGION ?? "us-east-1". */
    region?: string;
    /** AWS service name for SigV4. Defaults to "execute-api". */
    service?: string;
}

/**
 * Selects which of the caller role's service ids a call acts as. The custom
 * authorizer identifies the caller from the signed identity proof
 * ({@link IDENTITY_PROOF_HEADER}); this header only chooses among the ids that role is
 * bound to. Mirrors `SOURCE_SERVICE_HEADER` in Python's
 * `medialake_node_core.http_client`.
 */
export const SOURCE_SERVICE_HEADER = "X-Source-Service";

/**
 * Service identity pipeline-node Lambdas call internal APIs as. Mirrors
 * `PIPELINE_NODE_SERVICE_ID` in Python's `medialake_node_core.http_client`.
 */
export const PIPELINE_NODE_SERVICE_ID = "pipeline-node";

/**
 * Names the pipeline run a call belongs to. On Collections routes the custom
 * authorizer reads that run's own record to learn who started it, and decides the
 * call as that person (design: pipeline-run-as). The header only NAMES the run: the
 * authorizer checks the run belongs to the pipeline of the role that signed, and takes
 * the person from the record, never from here. Mirrors `EXECUTION_ID_HEADER` in
 * Python's `medialake_node_core.http_client`; a guardrail test keeps the three copies
 * (Python, this one, the authorizer's) equal.
 */
export const EXECUTION_ID_HEADER = "X-ML-Execution-Id";

/**
 * Warn at most once per container that signing is unavailable. A node can make
 * dozens of service calls per invocation and the message is identical each time;
 * once is enough to diagnose and does not drown the log.
 */
let _warnedUnsigned = false;

/**
 * Case-insensitive header presence check. HTTP header names are
 * case-insensitive, so a caller that already set `x-source-service` must not get
 * a second, differently-cased copy — two values for one header is ambiguous and
 * SigV4 signs the set it is given.
 */
function _hasHeader(headers: Record<string, string>, name: string): boolean {
    const target = name.toLowerCase();
    return Object.keys(headers).some((k) => k.toLowerCase() === target);
}

/**
 * Sign `init` with SigV4 and call `fetch` (or the injected `opts.fetchFn`).
 *
 * Signing uses the same AWS SDK modules and credential resolution as the
 * original ModelsClient.sign() private method.  If any signing dependency is
 * unavailable (import fails — typical in local/test environments without real
 * AWS SDK), the request is sent unsigned so tests stay hermetic.
 *
 * @param url   Full URL to request.
 * @param init  Standard fetch RequestInit (method, headers, body, …).
 * @param opts  Optional overrides: injectable fetchFn, region, service.
 */
export async function signedFetch(
    url: string,
    init: RequestInit,
    opts?: SignedFetchOptions,
): Promise<Response> {
    const region = opts?.region ?? process.env.AWS_REGION ?? "us-east-1";
    const service = opts?.service ?? "execute-api";
    const doFetch = opts?.fetchFn ?? (globalThis.fetch as typeof fetch);

    // Build a mutable headers record from whatever was passed in.
    const inputHeaders = init.headers;
    const baseHeaders: Record<string, string> = {};
    if (inputHeaders) {
        if (inputHeaders instanceof Headers) {
            inputHeaders.forEach((value, key) => { baseHeaders[key] = value; });
        } else if (Array.isArray(inputHeaders)) {
            for (const [key, value] of inputHeaders) baseHeaders[key] = value;
        } else {
            Object.assign(baseHeaders, inputHeaders);
        }
    }

    const method = init.method ?? "GET";
    const body = typeof init.body === "string" ? init.body : (init.body ?? "") as string;

    // Name the service id this caller acts as. A REQUEST authorizer has NO
    // `identity.userArn` (API Gateway only populates it for AWS_IAM methods) and does
    // not verify SigV4 on a CUSTOM method, so the caller is proven by the identity
    // proof added below; this header only selects among the service ids the proven
    // role is bound to (a pipeline role: `pipeline-node`). Without either the
    // authorizer fails closed with a generic UNAUTHORIZED.
    //
    // Set here rather than in each client (AssetAccessor, ModelsClient, …) because
    // this is the single egress point, exactly as Python sets it once in HttpClient.
    // A caller that supplies its own value keeps it.
    //
    // Set BEFORE signing so the header is covered by the signature — a header added
    // afterwards is not signed, and SigV4 rejects the request.
    if (service === "execute-api" && !_hasHeader(baseHeaders, SOURCE_SERVICE_HEADER)) {
        baseHeaders[SOURCE_SERVICE_HEADER] = PIPELINE_NODE_SERVICE_ID;
    }
    // Name the run this step belongs to, as Python's HttpClient does. Media Lake
    // services only, and before signing for the same reason as above. Outside an
    // invocation (a unit test, a tool script) there is no run to name.
    const executionId = currentExecutionId();
    if (service === "execute-api" && executionId && !_hasHeader(baseHeaders, EXECUTION_ID_HEADER)) {
        baseHeaders[EXECUTION_ID_HEADER] = executionId;
    }

    let signedHeaders: Record<string, string> = baseHeaders;

    try {
        // AWS SDK pieces provided by the layer build (not bundled into nodes).
        // The "as string" cast suppresses bundler static-analysis so the dynamic
        // imports remain truly dynamic — identical to ModelsClient's pattern.
        const [{ SignatureV4 }, { HttpRequest }, { Sha256 }, { defaultProvider }] = await Promise.all([
            import("@smithy/signature-v4" as string),
            import("@smithy/protocol-http" as string),
            import("@aws-crypto/sha256-js" as string),
            import("@aws-sdk/credential-provider-node" as string),
        ]);

        const u = new URL(url);
        const credentials = await defaultProvider()();
        // The signed caller identity the authorizer redeems at STS: a
        // presigned sts:GetCallerIdentity bound to this host. Added BEFORE signing so
        // it sits inside SignedHeaders with the identity headers. Only Media Lake API
        // calls carry it — a call to another AWS service never needs one.
        if (service === "execute-api") {
            baseHeaders[IDENTITY_PROOF_HEADER] = mintIdentityProof({
                audience: audienceForUrl(url),
                credentials,
                region,
            });
        }
        const signer = new SignatureV4({
            service,
            region,
            credentials,
            sha256: Sha256,
        });

        if (service === "execute-api") {
            // The caller proof rides inside the signature, so it cannot be moved
            // onto another call. The authorizer takes a proven node's tenant from
            // its pipeline role's tag (service-caller-proof design, section 8).
            const proof = await callerProofHeaders(
                url,
                (stsRegion) =>
                    new SignatureV4({
                        service: "sts",
                        region: stsRegion,
                        credentials: defaultProvider(),
                        sha256: Sha256,
                    }),
                HttpRequest,
            );
            Object.assign(baseHeaders, proof);
        }

        const req = new HttpRequest({
            method,
            protocol: u.protocol,
            hostname: u.hostname,
            path: u.pathname + (u.search || ""),
            headers: { ...baseHeaders, host: u.hostname },
            body,
        });

        const signed = await signer.sign(req);
        signedHeaders = signed.headers as Record<string, string>;
    } catch (err) {
        // WHY THIS IS NOT A SILENT FALLBACK
        //
        // Sending the request unsigned does not make it succeed — it makes the API
        // reject it. The custom authorizer answers
        //   INVALID_SIGNATURE: Unable to resolve service caller identity
        //   (no AWS_IAM userArn and no X-Source-Service header)
        // which surfaces to the caller as a generic UNAUTHORIZED, indistinguishable
        // from an expired user token and attributed to the wrong layer entirely.
        //
        // That cost a full diagnosis cycle: every JS-node call to the Asset Service
        // was arriving unsigned, and the only visible symptom was
        // `SubjectUnresolved: ... UNAUTHORIZED` on a node whose IAM policy plainly
        // allowed execute-api:Invoke. The bare `catch {}` here discarded the one
        // piece of information that explained it.
        //
        // The fallback still exists — unit tests run without the AWS SDK and must
        // stay hermetic — but it now says so, and it names the cause.
        const reason = err instanceof Error ? err.message : String(err);
        if (!_warnedUnsigned) {
            _warnedUnsigned = true;
            const message =
                "SigV4 signing unavailable — sending UNSIGNED. Any " +
                "authenticated endpoint will reject this with " +
                "INVALID_SIGNATURE/UNAUTHORIZED. In a deployed Lambda this " +
                "means the signing dependencies (@smithy/signature-v4, " +
                "@smithy/protocol-http, @aws-crypto/sha256-js, " +
                "@aws-sdk/credential-provider-node) are not resolvable at " +
                "runtime, or credentials could not be resolved.";
            // Named `aws_service` so it does not collide with the log's own
            // `service` field, which identifies the emitter.
            const extra = { reason, url, aws_service: service, region };
            const runLogger = currentLogger();
            if (runLogger) {
                // Through the run's logger, so the line carries node_run_id.
                runLogger.warn(message, extra);
            } else {
                // eslint-disable-next-line no-console
                console.warn(
                    JSON.stringify({ level: "WARNING", service: "node_middleware", message, ...extra }),
                );
            }
        }
        signedHeaders = baseHeaders;
    }

    const fetchInit: RequestInit = { ...init, headers: signedHeaders };
    if (!isRecording()) return doFetch(url, fetchInit);

    // Record the call — the request as sent (signing headers are dropped by the
    // recorder's allowlist) and the response, read from a CLONE so the caller
    // still gets an unread body.
    const kind = opts?.recordKind ?? "http";
    const operation =
        kind === "models" ? `${method.toUpperCase()} ${new URL(url).pathname}` : method.toUpperCase();
    const request = { headers: recordHeaders(signedHeaders), body: parseBody(body) };
    const started = performance.now();
    let resp: Response;
    try {
        resp = await doFetch(url, fetchInit);
    } catch (err) {
        record({
            kind,
            target: url,
            operation,
            request,
            durationMs: performance.now() - started,
            error: `${(err as Error)?.name ?? "Error"}: ${(err as Error)?.message ?? String(err)}`,
        });
        throw err;
    }
    let responseBody: unknown = null;
    try {
        responseBody = parseBody(await resp.clone().text());
    } catch {
        responseBody = null;
    }
    record({
        kind,
        target: url,
        operation,
        request,
        response: { headers: recordHeaders(resp.headers), body: responseBody },
        status: resp.status,
        durationMs: performance.now() - started,
    });
    return resp;
}
