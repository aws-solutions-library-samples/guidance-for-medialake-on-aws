/**
 * The JSON Schema a native enforcement mode sends to the provider's constrained
 * decoder, derived from the output contract's schema.
 *
 * A nullable or multi-type field can be spelled two ways in JSON Schema:
 * `{"type": ["string", "null"]}` or `{"anyOf": [{"type": "string"}, {"type": "null"}]}`.
 * They mean the same thing, but providers do not treat them the same. Anthropic's own
 * SDKs always send the `anyOf` spelling (their strict-schema transform does not
 * accept a `type` array at all), and the AI SDK passes a `type` array through to
 * Bedrock's `output_config.format` verbatim. A contract whose only change was two
 * nullable fields in the `type`-array spelling was answered by Claude on Bedrock
 * with an empty, schema-valid shell (`[]` and `""` everywhere) and HTTP 200, which
 * the backstop validator cannot tell from a real answer.
 *
 * {@link toNativeWireSchema} rewrites every `type` array into the equivalent
 * `anyOf`, one branch per type, so the decoder only ever sees the spelling the
 * provider's own tooling uses. Only the WIRE copy changes: the contract's schema
 * stays as written, and the backstop validator checks the answer against it.
 *
 * Pure TypeScript — NO AWS SDK imports.
 */

type Json = Record<string, unknown>;

/** Annotations that describe the whole value, kept on the outer schema. */
const ANNOTATION_KEYWORDS = new Set(['title', 'description', 'default', 'examples', '$comment']);

/** Keywords whose value maps NAMES to subschemas. */
const SUBSCHEMA_MAP_KEYWORDS = new Set([
    'properties',
    'patternProperties',
    '$defs',
    'definitions',
    'dependentSchemas',
]);

/** Keywords whose value is a list of subschemas. */
const SUBSCHEMA_LIST_KEYWORDS = new Set(['anyOf', 'oneOf', 'allOf', 'prefixItems']);

/** Keywords whose value is one subschema (or, for `items`, possibly a list). */
const SUBSCHEMA_KEYWORDS = new Set([
    'items',
    'additionalProperties',
    'additionalItems',
    'contains',
    'not',
    'if',
    'then',
    'else',
    'propertyNames',
    'unevaluatedProperties',
    'unevaluatedItems',
]);

function isRecord(value: unknown): value is Json {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** True when `value` is an instance of the JSON Schema type `type`. */
function valueHasType(value: unknown, type: string): boolean {
    switch (type) {
        case 'null':
            return value === null;
        case 'array':
            return Array.isArray(value);
        case 'object':
            return isRecord(value);
        case 'integer':
            return typeof value === 'number' && Number.isInteger(value);
        case 'number':
            return typeof value === 'number';
        case 'string':
            return typeof value === 'string';
        case 'boolean':
            return typeof value === 'boolean';
        default:
            return false;
    }
}

/** Recurse into every subschema position of `node`, leaving data keywords alone. */
function mapSubschemas(node: Json, depth: number): Json {
    const out: Json = {};
    for (const [key, value] of Object.entries(node)) {
        if (SUBSCHEMA_MAP_KEYWORDS.has(key) && isRecord(value)) {
            out[key] = Object.fromEntries(
                Object.entries(value).map(([name, sub]) => [name, rewrite(sub, depth + 1)]),
            );
        } else if (SUBSCHEMA_LIST_KEYWORDS.has(key) && Array.isArray(value)) {
            out[key] = value.map((sub) => rewrite(sub, depth + 1));
        } else if (SUBSCHEMA_KEYWORDS.has(key)) {
            out[key] = Array.isArray(value)
                ? value.map((sub) => rewrite(sub, depth + 1))
                : rewrite(value, depth + 1);
        } else {
            out[key] = value;
        }
    }
    return out;
}

/**
 * One `anyOf` branch for `type`: the type plus the keywords that constrain it.
 * `enum`/`const` keep only the values of that type, because a branch whose enum
 * holds a value of another type is refused by Anthropic's validator. Returns null
 * when the enum or const leaves no value of this type, so the branch would match
 * nothing.
 */
function branchFor(type: string, constraints: Json): Json | null {
    if (type === 'null') return { type: 'null' };
    const branch: Json = { type, ...constraints };
    if (Array.isArray(constraints.enum)) {
        const values = constraints.enum.filter((v) => valueHasType(v, type));
        if (values.length === 0) return null;
        branch.enum = values;
    }
    if ('const' in constraints && !valueHasType(constraints.const, type)) return null;
    return branch;
}

function rewrite(schema: unknown, depth: number): unknown {
    // A `$ref` cycle cannot recurse here (refs are not followed), but bound the
    // walk anyway; no response schema nests this deep.
    if (!isRecord(schema) || depth > 64) return schema;
    const node = mapSubschemas(schema, depth);
    if (!Array.isArray(node.type)) return node;

    const types = [...new Set(node.type.map(String))];
    if (types.length === 1) return { ...node, type: types[0] };

    // An existing anyOf/oneOf would have to be intersected with the new one; that
    // is rare enough to leave the schema exactly as written.
    if ('anyOf' in node || 'oneOf' in node) return node;

    const annotations: Json = {};
    const constraints: Json = {};
    for (const [key, value] of Object.entries(node)) {
        if (key === 'type') continue;
        (ANNOTATION_KEYWORDS.has(key) ? annotations : constraints)[key] = value;
    }
    const branches = types.map((t) => branchFor(t, constraints)).filter((b): b is Json => b !== null);
    if (branches.length === 1) return { ...annotations, ...branches[0] };
    return { ...annotations, anyOf: branches };
}

/**
 * The schema to hand a provider's native structured-output or forced-tool facility.
 * Every `type` array becomes the equivalent `anyOf`; everything else is unchanged.
 * The input is not mutated.
 */
export function toNativeWireSchema(schema: Json): Json {
    return rewrite(schema, 0) as Json;
}
