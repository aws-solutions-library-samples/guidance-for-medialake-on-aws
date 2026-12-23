/**
 * Runtime resolution of `{{nodes.*}}` config variables.
 *
 * `{{prev.*}}` is deliberately NOT supported and is REFUSED. It meant
 * `input_sources[0]` — "whichever inbound edge the compiler happened to order
 * first" — so in a fan-in it named a different upstream depending on edge order,
 * and inserting a node upstream silently repointed every reference to it.
 *
 * Byte-for-byte peer of the Python middleware's
 * `medialake_node_core/node_variable_resolver.py` — `runtime_parity.test.mjs`
 * pins the two together. Before this existed, JS nodes declared
 * `supports_variables: true` in their manifests while the JS runtime never
 * resolved anything: every `{{nodes.<alias>.output.*}}` reference reached the
 * handler verbatim.
 *
 * Pipeline node configs declare cross-node data references via handlebars
 * templates like `{{nodes.manual_trigger.output.asset_id}}`. These are
 * resolved at runtime (not at ASL generation or deploy time) because node
 * outputs live in S3 under the execution prefix — not in SFN state, which
 * only carries `payload_uri`/`output_uri` per the S3 URI protocol.
 *
 * Resolution algorithm (same as Python):
 * 1. Walk all string values in `config` looking for `{{nodes.<alias>.*}}`
 *    patterns.
 * 2. For each unique alias referenced, fetch that node's `output.json` from
 *    the execution prefix (`<prefix>/nodes/<instance_id>/output.json`).
 * 3. Resolve the dotted path against the fetched output's `data` dict.
 * 4. Substitute: full-string matches replace with the raw value (preserving
 *    type); partial matches within a larger string are stringified (strings
 *    verbatim, everything else as JSON — the same text Python produces).
 * 5. Any reference that did not resolve (unknown alias, no output, a path that
 *    is absent or null) throws `UnresolvedReferenceError` listing every miss.
 *
 * A path may index an array: `items[0].title`, `items[-1]`, or the dotted
 * `items.0`. A reference may end in `?? <default>` (a JSON literal), used when the
 * value is missing; a defaulted reference is never an unresolved one. The `trigger-output/2` envelope gets
 * snake_case aliases for its camelCase keys (`withTriggerSpellingAliases`), so
 * the shipped `{{nodes.<trigger>.output.asset_id}}` references resolve. Only a
 * MISSING `output.json` of a trigger instance (`triggerInstances`) falls back to
 * the trigger payload; any other node with no output is unresolved. Any other
 * read failure is thrown for the wrapper to classify.
 *
 * The `aliases` map (alias → instance_id) is baked into the SFN context
 * block by the ASL generator.
 */

import { isMissingObject } from "./s3.ts";
import type { S3Helpers } from "./s3.ts";

/** A config still references `{{prev.*}}`, which is no longer resolvable. */
export class PrevReferenceError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "PrevReferenceError";
    }
}

/**
 * One or more `{{nodes.*}}` references did not resolve. `references` lists every
 * one as `[reference, reason]`. Peer of Python's `UnresolvedReferenceError`.
 */
export class UnresolvedReferenceError extends Error {
    references: Array<[string, string]>;
    constructor(references: Array<[string, string]>) {
        const listed = references.map(([ref, reason]) => `${ref} (${reason})`).join("; ");
        super(
            `${references.length} config reference(s) did not resolve: ${listed}. A node ` +
                "cannot run on a reference it could not resolve; the literal template " +
                "would otherwise reach the handler.",
        );
        this.name = "UnresolvedReferenceError";
        this.references = references;
    }
}


// `{{nodes.<alias>.output.<path>}}` with an optional `?? <default>`; byte-identical to
// the Python _NODES_PATTERN (runtime_parity.test.mjs). Groups: alias, path, default.
const NODES_PATTERN = /\{\{nodes\.([a-zA-Z0-9_]+)\.output\.([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+|\[-?[0-9]+\])*)(?:\s*\?\?\s*(\"[^\"\\\\]*\"|-?[0-9]+(?:\.[0-9]+)?|true|false|null))?\}\}/g;
const PATH_STEP = /\[(-?[0-9]+)\]|([a-zA-Z0-9_]+)/g;
/** Marks "no `??` default given" (`null` is a valid default: `?? null`). */
const NO_DEFAULT = Symbol("no-default");
//: Retained only to REFUSE it: a config still carrying {{prev.*}} must fail
//: loudly rather than resolve to something plausible. Mirrors the Python
//: _PREV_PATTERN exactly — runtime_parity.test.mjs asserts the two are identical.
const PREV_PATTERN = /\{\{prev\.[a-zA-Z0-9_.]+\}\}/g;

interface ResolverLogger {
    error(message: string, extra?: Record<string, unknown>): void;
    debug?(message: string, extra?: Record<string, unknown>): void;
}

export interface ResolveNodeVariablesOptions {
    aliases: Record<string, string>;
    s3: S3Helpers;
    logger?: ResolverLogger;
    /** Trigger instance ids (SFN context `trigger_instances`): the only nodes whose
     *  missing output.json falls back to the seeded trigger payload. */
    triggerInstances?: readonly string[];
}

/**
 * Walk a reference path (`a.b[0].c`; a numeric segment also indexes a list).
 * Undefined/null on any miss. Mirrors Python `resolve_reference_path`.
 */
export const resolvePath = (data: unknown, path: string): unknown => {
    let current: unknown = data;
    for (const [, index, key] of path.matchAll(PATH_STEP)) {
        const step = index ?? key;
        if (current !== null && typeof current === "object" && !Array.isArray(current) && index === undefined) {
            current = Object.prototype.hasOwnProperty.call(current, step)
                ? (current as Record<string, unknown>)[step]
                : undefined;
        } else if (Array.isArray(current) && (index !== undefined || /^-?[0-9]+$/.test(step))) {
            let i = Number(step);
            if (i < -current.length || i >= current.length) return undefined;
            if (i < 0) i += current.length;
            current = current[i];
        } else {
            return undefined;
        }
        if (current === undefined || current === null) return current;
    }
    return current;
};

/** The value of a `?? <default>` literal, or NO_DEFAULT when absent. */
const parseDefault = (literal: string | undefined): unknown =>
    literal === undefined ? NO_DEFAULT : JSON.parse(literal);

/** A default as text inside a larger string: strings verbatim, null empty. */
const embedDefault = (value: unknown): string =>
    value === null ? "" : typeof value === "string" ? value : JSON.stringify(value);

const CAMEL_BOUNDARY = /(?<=[a-z0-9])(?=[A-Z])/g;
const snake = (name: string): string => name.replace(CAMEL_BOUNDARY, "_").toLowerCase();

const normalizeSpelling = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(normalizeSpelling);
    if (value !== null && typeof value === "object") {
        const out: Record<string, unknown> = {};
        for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
            out[key] = normalizeSpelling(item);
        }
        for (const [key, item] of Object.entries(out)) {
            const alias = snake(key);
            if (alias !== key && !(alias in out)) out[alias] = item;
        }
        return out;
    }
    return value;
};

/**
 * Expose snake_case aliases for the trigger envelope's camelCase keys, at every
 * depth, and lift `subject.assetId` to top-level `asset_id`/`assetId`.
 *
 * Port of the Python resolver's `with_trigger_spelling_aliases`. Shipped
 * templates ask for `{{nodes.<trigger>.output.asset_id}}` while the
 * `trigger-output/2` envelope spells it `assetId`; without this the reference
 * reached a JS handler as the literal template string.
 */
export function withTriggerSpellingAliases(
    payload: Record<string, unknown>,
): Record<string, unknown> {
    const merged = normalizeSpelling(payload) as Record<string, unknown>;
    const subject = payload.subject;
    if (subject !== null && typeof subject === "object" && !Array.isArray(subject)) {
        const s = subject as Record<string, unknown>;
        const subjectAsset = s.assetId || s.asset_id;
        if (subjectAsset) {
            if (!("asset_id" in merged)) merged.asset_id = subjectAsset;
            if (!("assetId" in merged)) merged.assetId = subjectAsset;
        }
    }
    return merged;
}

const isTriggerEnvelope = (data: unknown): data is Record<string, unknown> =>
    data !== null &&
    typeof data === "object" &&
    String((data as Record<string, unknown>).schema ?? "").startsWith("trigger-output/");

/**
 * Resolve `{{nodes.*}}` templates in a node config; refuse `{{prev.*}}`.
 *
 * Returns a NEW config object; the input is never mutated. Throws
 * `UnresolvedReferenceError` listing every reference that did not resolve.
 */
export async function resolveNodeVariables(
    config: Record<string, unknown>,
    opts: ResolveNodeVariablesOptions,
): Promise<Record<string, unknown>> {
    const { aliases, s3, logger } = opts;
    const triggers = new Set(opts.triggerInstances ?? []);
    const outputCache = new Map<string, Record<string, unknown> | null>();

    const triggerPayloadUri = (): string => {
        // node_output_uri → `s3://{bucket}/{prefix}nodes/{id}/output.json`;
        // swap the suffix rather than hand-building an S3 key.
        const sample = s3.nodeOutputUri("_");
        const root = sample.split("nodes/_/output.json")[0];
        return `${root}trigger/payload.json`;
    };

    const loadTriggerPayload = async (): Promise<Record<string, unknown> | null> => {
        // The trigger node produces no output.json — its "output" is the
        // trigger event payload seeded at `{prefix}/trigger/payload.json`.
        // The canonical payload is flat (asset_id, asset, uri, ...); legacy
        // payloads carry a `detail` envelope, flattened as a fallback.
        let raw: unknown;
        try {
            raw = await s3.getJson(triggerPayloadUri());
        } catch (err) {
            if (!isMissingObject(err)) throw err;
            return null;
        }
        if (raw === null || typeof raw !== "object" || Array.isArray(raw)) return null;
        const record = raw as Record<string, unknown>;
        if ("asset_id" in record || "assetId" in record || "uri" in record) {
            return withTriggerSpellingAliases(record);
        }
        const detail = record.detail;
        if (detail !== null && typeof detail === "object" && !Array.isArray(detail)) {
            const merged: Record<string, unknown> = { ...(detail as Record<string, unknown>) };
            merged.detail ??= detail;
            return withTriggerSpellingAliases(merged);
        }
        return withTriggerSpellingAliases(record);
    };

    const fetchOutput = async (
        instanceId: string,
    ): Promise<Record<string, unknown> | null> => {
        const cached = outputCache.get(instanceId);
        if (cached !== undefined) return cached;
        // No data bucket wired (local invocation): nothing can be read.
        if (!s3.bucket) return null;
        let data: Record<string, unknown> | null;
        try {
            const raw = await s3.getJson(s3.nodeOutputUri(instanceId));
            data =
                raw !== null && typeof raw === "object"
                    ? ((raw as Record<string, unknown>).data as Record<string, unknown>) ?? raw
                    : {};
        } catch (err) {
            if (!isMissingObject(err)) throw err;
            // No output.json. Only a trigger (one the worker did not seed an
            // output.json for) stands in its payload; any other node did not run.
            data = triggers.has(instanceId) ? await loadTriggerPayload() : null;
            if (data === null) {
                logger?.debug?.("Could not fetch output", {
                    instance_id: instanceId,
                    error: String(err),
                });
            }
        }
        // The trigger worker seeds `nodes/<trigger>/output.json` with the
        // camelCase `trigger-output/2` envelope; templates are snake_case. Keyed
        // on the envelope's own `schema` so a typo against an ordinary node's
        // output still reads as unresolved.
        if (isTriggerEnvelope(data)) data = withTriggerSpellingAliases(data);
        outputCache.set(instanceId, data);
        return data;
    };

    const unresolved: Array<[string, string]> = [];

    /** `[value, undefined]` when the reference resolves, else `[undefined, reason]`. */
    const lookup = async (alias: string, path: string): Promise<[unknown, string | undefined]> => {
        const instanceId = aliases[alias];
        if (!instanceId) return [undefined, `no node has alias '${alias}'`];
        const outputData = await fetchOutput(instanceId);
        if (outputData === null) return [undefined, `node '${alias}' (${instanceId}) has no output`];
        const result = resolvePath(outputData, path);
        if (result === undefined || result === null) {
            return [undefined, `node '${alias}' output has no value at '${path}'`];
        }
        return [result, undefined];
    };

    const miss = (reference: string, reason: string): void => {
        unresolved.push([reference, reason]);
        logger?.error("Unresolved node variable", { value: reference, reason });
    };

    const substitute = async (value: unknown): Promise<unknown> => {
        if (typeof value !== "string") {
            if (Array.isArray(value)) {
                const out: unknown[] = [];
                for (const item of value) out.push(await substitute(item));
                return out;
            }
            if (value !== null && typeof value === "object") {
                const record = value as Record<string, unknown>;
                // An inline prompt: its body is Handlebars the Prompt
                // Service renders, and a {{nodes.*}} lookalike in it is the author's
                // text, not a reference. Upstream values reach it only through `variables`.
                const inline = record.inline;
                const keepInline = inline !== null && typeof inline === "object" && !Array.isArray(inline);
                const out: Record<string, unknown> = {};
                for (const [k, v] of Object.entries(record)) {
                    out[k] = keepInline && k === "inline" ? v : await substitute(v);
                }
                return out;
            }
            return value;
        }

        if (new RegExp(PREV_PATTERN.source).test(value)) {
            throw new PrevReferenceError(
                `{{prev.*}} is no longer supported (${JSON.stringify(value)}). It meant ` +
                    '"whichever inbound edge the compiler ordered first", so in a fan-in it ' +
                    "named a different upstream depending on edge order. Reference the " +
                    "upstream node by its alias: {{nodes.<alias>.output.<path>}}.",
            );
        }

        // The ENTIRE string is one reference: substitute the value itself (type kept).
        const fullNodes = new RegExp(`^${NODES_PATTERN.source}$`).exec(value);
        if (fullNodes) {
            const [result, reason] = await lookup(fullNodes[1], fullNodes[2]);
            if (reason !== undefined) {
                // A `?? <default>` stands in for a missing value, so it is not a miss.
                const fallback = parseDefault(fullNodes[3]);
                if (fallback !== NO_DEFAULT) return fallback;
                miss(value, reason);
                return value;
            }
            return result;
        }

        // EMBEDDED references: stringified into the surrounding text (strings
        // verbatim, everything else as JSON — Python's `_embed`). Sequential,
        // because the async fetch cannot ride String.replace.
        let resolved = value;
        for (const match of [...value.matchAll(NODES_PATTERN)]) {
            const [token, alias, path, literal] = match;
            const [result, reason] = await lookup(alias, path);
            let text: string;
            if (reason === undefined) {
                text = typeof result === "string" ? result : JSON.stringify(result);
            } else {
                const fallback = parseDefault(literal);
                if (fallback === NO_DEFAULT) {
                    miss(token, reason);
                    continue;
                }
                text = embedDefault(fallback);
            }
            resolved = resolved.split(token).join(text);
        }
        return resolved;
    };

    const resolvedConfig = (await substitute(config)) as Record<string, unknown>;
    if (unresolved.length > 0) throw new UnresolvedReferenceError(unresolved);
    return resolvedConfig;
}
