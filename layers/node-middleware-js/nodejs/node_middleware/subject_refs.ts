/**
 * `{{subject.*}}` config references — peer of Python's `medialake_node_core/subject_refs.py`.
 *
 * The subject is the asset the run was launched on. A node DECLARES what it needs
 * from it once, in its manifest's `consumes` block, and a config template only
 * references the result:
 *
 *     {{subject.url}}                                 the primary component's URL
 *     {{subject.uri}}                                 its s3:// URI
 *     {{subject.assetId}} / .purpose / .representationId / .structure / .componentCount
 *     {{subject.component(role=audio.dialogue).url}}  one component by role
 *
 * Every unresolvable reference THROWS. Same grammar, same accessors and the same
 * messages as Python; `runtime_parity.test.mjs` pins the regexes together.
 */

import type { ResolvedComponent, ResolvedSubject } from "./assets.ts";

/** `{{subject.component(role=<role>).<accessor>}}` — a specific component. */
export const COMPONENT_RE =
    /\{\{\s*subject\.component\(\s*role\s*=\s*([A-Za-z0-9_.\-]+)\s*\)\.([A-Za-z]+)\s*\}\}/;
/** `{{subject.<accessor>}}` — the subject itself or its primary component. */
export const SUBJECT_RE = /\{\{\s*subject\.([A-Za-z]+)\s*\}\}/;

const SUBJECT_ACCESSORS = new Set([
    "assetId",
    "representationId",
    "purpose",
    "structure",
    "componentCount",
]);
const COMPONENT_ACCESSORS = new Set(["url", "uri", "role", "kind", "format", "componentId"]);

/** A `{{subject.*}}` reference names something that does not exist. */
export class SubjectRefError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "SubjectRefError";
    }
}

function subjectValue(subject: ResolvedSubject, accessor: string): unknown {
    switch (accessor) {
        case "assetId":
            return subject.assetId;
        case "representationId":
            return subject.representationId;
        case "purpose":
            return subject.purpose;
        case "structure":
            return subject.structure;
        case "componentCount":
            return subject.components.length;
        default: {
            const all = [...SUBJECT_ACCESSORS, ...COMPONENT_ACCESSORS].sort().join(", ");
            throw new SubjectRefError(`unknown subject accessor '${accessor}'; expected one of ${all}`);
        }
    }
}

async function componentValue(
    subject: ResolvedSubject,
    component: ResolvedComponent,
    accessor: string,
): Promise<unknown> {
    switch (accessor) {
        case "url":
            return subject.url(component.componentId);
        case "uri":
            return component.uri;
        case "role":
            return component.role;
        case "kind":
            return component.kind;
        case "format":
            return component.format;
        case "componentId":
            return component.componentId;
        default:
            throw new SubjectRefError(
                `unknown component accessor '${accessor}'; expected one of ${[...COMPONENT_ACCESSORS].sort().join(", ")}`,
            );
    }
}

async function resolveOne(subject: ResolvedSubject, accessor: string): Promise<unknown> {
    if (SUBJECT_ACCESSORS.has(accessor)) return subjectValue(subject, accessor);
    // Component accessors fall through to the PRIMARY component.
    if (COMPONENT_ACCESSORS.has(accessor)) return componentValue(subject, subject.primary(), accessor);
    return subjectValue(subject, accessor); // throws with the full accessor list
}

async function resolveComponentRef(
    subject: ResolvedSubject,
    role: string,
    accessor: string,
): Promise<unknown> {
    const matches = subject.byRole(role);
    if (matches.length === 0) {
        const available = subject.components.map((c) => c.role).sort().join(", ") || "(none)";
        throw new SubjectRefError(
            `asset '${subject.assetId}' has no component with role '${role}'; available roles: ${available}`,
        );
    }
    if (matches.length > 1) {
        const spelled = matches.map((c) => c.role).sort().join(", ");
        throw new SubjectRefError(
            `role '${role}' matches ${matches.length} components on asset '${subject.assetId}' (${spelled}); name one exactly`,
        );
    }
    return componentValue(subject, matches[0], accessor);
}

const global = (re: RegExp): RegExp => new RegExp(re.source, "g");
const whole = (re: RegExp): RegExp => new RegExp(`^${re.source}$`);

/** Replace every match of `re` in `value` using an async replacer. */
async function replaceAsync(
    value: string,
    re: RegExp,
    replacer: (match: RegExpMatchArray) => Promise<string>,
): Promise<string> {
    let out = "";
    let last = 0;
    for (const match of value.matchAll(global(re))) {
        out += value.slice(last, match.index) + (await replacer(match));
        last = (match.index ?? 0) + match[0].length;
    }
    return out + value.slice(last);
}

async function substitute(value: string, subject: ResolvedSubject): Promise<unknown> {
    const trimmed = value.trim();
    // A string that is EXACTLY one reference returns the raw typed value.
    const wholeComponent = whole(COMPONENT_RE).exec(trimmed);
    if (wholeComponent) return resolveComponentRef(subject, wholeComponent[1], wholeComponent[2]);
    const wholeSubject = whole(SUBJECT_RE).exec(trimmed);
    if (wholeSubject) return resolveOne(subject, wholeSubject[1]);

    const afterComponents = await replaceAsync(value, COMPONENT_RE, async (m) =>
        String(await resolveComponentRef(subject, m[1], m[2])),
    );
    return replaceAsync(afterComponents, SUBJECT_RE, async (m) => String(await resolveOne(subject, m[1])));
}

async function walk(node: unknown, subject: ResolvedSubject): Promise<unknown> {
    if (typeof node === "string") return node.includes("{{") ? substitute(node, subject) : node;
    if (Array.isArray(node)) {
        const out: unknown[] = [];
        for (const item of node) out.push(await walk(item, subject));
        return out;
    }
    if (node !== null && typeof node === "object") {
        const out: Record<string, unknown> = {};
        for (const [key, value] of Object.entries(node)) out[key] = await walk(value, subject);
        return out;
    }
    return node;
}

/** Whether `config` contains any `{{subject.*}}` reference. */
export function collectSubjectRefs(config: Record<string, unknown>): boolean {
    const serialized = JSON.stringify(config ?? {});
    return SUBJECT_RE.test(serialized) || COMPONENT_RE.test(serialized);
}

/**
 * A copy of `config` with every `{{subject.*}}` reference resolved.
 *
 * @throws SubjectRefError an unknown accessor, an absent role, or a reference
 *   while the run has no subject — a pipeline authored to act on an asset and
 *   launched without one.
 */
export async function resolveSubjectRefs(
    config: Record<string, unknown>,
    subject: ResolvedSubject | null,
): Promise<Record<string, unknown>> {
    if (!collectSubjectRefs(config)) return config;
    if (subject === null) {
        throw new SubjectRefError(
            "config references {{subject.*}} but this run has no subject asset; " +
                "either launch it on an asset or remove the reference",
        );
    }
    return (await walk(config, subject)) as Record<string, unknown>;
}
