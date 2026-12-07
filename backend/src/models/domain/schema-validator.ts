/**
 * Minimal JSON Schema structural validator for `post_hoc_validate` enforcement
 * also used as the backstop on the native modes' answers.
 *
 * Deliberately NOT a full JSON Schema implementation. `ajv` is not a dependency
 * of this service, and adding a 120 KB validator with a `Function`-constructing
 * compiler to a Lambda cold path is a poor trade for the job actually needed
 * here: confirming that a model's JSON response has the fields the output
 * contract asked for, with the right kinds of values.
 *
 * Supported: `type` (all seven), `properties`, `required`, `items`, `enum`,
 * `const`, `minimum`/`maximum`, `minLength`/`maxLength`, `minItems`/`maxItems`,
 * `additionalProperties: false`, `nullable`, and `$defs`/`$ref` for local refs.
 *
 * NOT supported, and reported as such rather than silently passed: `allOf`,
 * `anyOf`, `oneOf`, `not`, `patternProperties`, `pattern`, `format`,
 * remote `$ref`. A contract using one of those must be enforced natively
 * (`native_structured_output`) rather than post hoc — {@link schemaIsValidatable}
 * lets the caller check before choosing. The native backstop asks a narrower
 * question, {@link schemaIsCheckableIgnoringLeafAssertions}: it skips `pattern`
 * and `format` (skipping one can only miss a violation) and checks the rest.
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

type Json = Record<string, unknown>;

/** One place the response failed to match the schema. */
export interface SchemaViolation {
    /** JSON Pointer-ish path into the response, e.g. `segments[0].label`. */
    path: string;
    message: string;
}

export interface ValidationResult {
    valid: boolean;
    violations: SchemaViolation[];
}

/** Keywords this validator cannot honour; presence means "enforce natively". */
const UNSUPPORTED_KEYWORDS = [
    'allOf',
    'anyOf',
    'oneOf',
    'not',
    'if',
    'then',
    'else',
    'patternProperties',
    'pattern',
    'format',
    'dependentSchemas',
    'dependentRequired',
];

/**
 * Keywords whose value maps NAMES to subschemas. The names are not keywords: a
 * property called `pattern` (the speaker-name extraction prompt has one) is not the
 * `pattern` keyword, and reading it as one made a fully checkable schema look
 * unvalidatable.
 */
const NAME_MAP_KEYWORDS = ['properties', '$defs', 'definitions', 'patternProperties', 'dependentSchemas'];

/** Keywords whose value is instance DATA, not schema; nothing inside them is a keyword. */
const DATA_KEYWORDS = ['enum', 'const', 'default', 'examples'];

/**
 * Whether this validator can meaningfully check the schema.
 *
 * Returns the offending keywords rather than a bare boolean so a caller can say
 * WHY post-hoc validation is unavailable. Silently passing a schema we cannot
 * check would be worse than refusing it: the contract would appear enforced.
 */
export function schemaIsValidatable(schema: Json): { validatable: boolean; unsupported: string[] } {
    const found = new Set<string>();

    const walk = (node: unknown, depth: number): void => {
        // Depth-bound the walk: a `$ref` cycle in $defs would otherwise recurse
        // forever, and no realistic response schema nests past a few levels.
        if (depth > 32 || node === null || typeof node !== 'object') return;
        if (Array.isArray(node)) {
            for (const item of node) walk(item, depth + 1);
            return;
        }
        for (const [key, value] of Object.entries(node as Json)) {
            if (UNSUPPORTED_KEYWORDS.includes(key)) found.add(key);
            if (key === '$ref' && typeof value === 'string' && !value.startsWith('#/')) {
                found.add('$ref (remote)');
            }
            if (DATA_KEYWORDS.includes(key)) continue;
            if (NAME_MAP_KEYWORDS.includes(key) && value && typeof value === 'object' && !Array.isArray(value)) {
                for (const subschema of Object.values(value as Json)) walk(subschema, depth + 1);
                continue;
            }
            walk(value, depth + 1);
        }
    };

    walk(schema, 0);
    return { validatable: found.size === 0, unsupported: [...found] };
}

/**
 * Keywords this validator skips without risking a false violation: assertions on a
 * single string value. Skipping one can only MISS a violation, never invent one.
 * Every other unsupported keyword can change what an object may contain (a combinator
 * adding properties under `additionalProperties: false`, a pattern-keyed property), so
 * checking around it could refuse a correct answer.
 */
const LEAF_STRING_KEYWORDS = ['pattern', 'format'];

/**
 * Whether the schema can be checked soundly when its leaf string assertions are
 * skipped — the backstop a native mode needs.
 *
 * `schemaIsValidatable` is right for `post_hoc_validate`, where the check IS the
 * enforcement and an unchecked `pattern` must be stated. A native mode's provider is
 * supposed to have enforced everything already; the backstop only has to catch what
 * it demonstrably did not, such as a missing required property. Refusing to look at a
 * whole schema because one string carries a `pattern` would let `{}` through again.
 */
export function schemaIsCheckableIgnoringLeafAssertions(schema: Json): {
    checkable: boolean;
    skipped: string[];
} {
    const { unsupported } = schemaIsValidatable(schema);
    const blocking = unsupported.filter((k) => !LEAF_STRING_KEYWORDS.includes(k));
    return {
        checkable: blocking.length === 0,
        skipped: unsupported.filter((k) => LEAF_STRING_KEYWORDS.includes(k)),
    };
}

/** Resolve a local `#/$defs/Name` (or `#/definitions/Name`) pointer. */
function resolveRef(ref: string, root: Json): Json | null {
    if (!ref.startsWith('#/')) return null;
    let node: unknown = root;
    for (const rawSegment of ref.slice(2).split('/')) {
        // JSON Pointer escapes: `~1` is `/`, `~0` is `~`. Unescaping `~1` first
        // would corrupt a literal `~01`.
        const segment = rawSegment.replace(/~1/g, '/').replace(/~0/g, '~');
        if (node === null || typeof node !== 'object') return null;
        node = (node as Json)[segment];
    }
    return node && typeof node === 'object' ? (node as Json) : null;
}

/** The JSON type name of a value, as JSON Schema spells it. */
function jsonTypeOf(value: unknown): string {
    if (value === null) return 'null';
    if (Array.isArray(value)) return 'array';
    const t = typeof value;
    if (t === 'number') return Number.isInteger(value) ? 'integer' : 'number';
    if (t === 'boolean') return 'boolean';
    if (t === 'string') return 'string';
    if (t === 'object') return 'object';
    return 'unknown';
}

/** True when `actual` satisfies the schema's declared `type`. */
function typeMatches(declared: string, actual: string): boolean {
    // An integer is a number; a number is not an integer. JSON has one numeric
    // type, so `3` arriving for a `number` field is correct, and `3.5` arriving
    // for an `integer` field is not.
    if (declared === 'number') return actual === 'number' || actual === 'integer';
    return declared === actual;
}

function join(path: string, key: string): string {
    return path ? `${path}.${key}` : key;
}

/**
 * Validate `value` against `schema`.
 *
 * @param value - the parsed model response
 * @param schema - a Draft 2020-12 schema restricted to the supported keywords
 */
export function validateAgainstSchema(value: unknown, schema: Json): ValidationResult {
    const violations: SchemaViolation[] = [];
    validateNode(value, schema, '', schema, violations, 0);
    return { valid: violations.length === 0, violations };
}

function validateNode(
    value: unknown,
    schema: Json,
    path: string,
    root: Json,
    violations: SchemaViolation[],
    depth: number,
): void {
    if (depth > 32) return;

    if (typeof schema.$ref === 'string') {
        const target = resolveRef(schema.$ref, root);
        if (target) {
            validateNode(value, target, path, root, violations, depth + 1);
            return;
        }
        violations.push({ path, message: `unresolvable $ref '${schema.$ref}'` });
        return;
    }

    // `nullable: true` (OpenAPI-style) and a `null` member in a type array both
    // mean the same thing to a caller; honour either.
    const declaredTypes = Array.isArray(schema.type)
        ? schema.type.map(String)
        : typeof schema.type === 'string'
          ? [schema.type]
          : [];
    if (schema.nullable === true && !declaredTypes.includes('null')) declaredTypes.push('null');

    const actualType = jsonTypeOf(value);

    if (declaredTypes.length > 0 && !declaredTypes.some((t) => typeMatches(t, actualType))) {
        violations.push({
            path,
            message: `expected type ${declaredTypes.join(' | ')}, received ${actualType}`,
        });
        // Further keyword checks on a wrong-typed value would produce noise that
        // hides the one real problem.
        return;
    }

    if (Array.isArray(schema.enum) && !schema.enum.some((allowed) => deepEqual(allowed, value))) {
        violations.push({
            path,
            message: `value ${JSON.stringify(value)} is not one of the ${schema.enum.length} allowed values`,
        });
    }
    if ('const' in schema && !deepEqual(schema.const, value)) {
        violations.push({ path, message: `expected constant ${JSON.stringify(schema.const)}` });
    }

    if (actualType === 'string' && typeof value === 'string') {
        if (typeof schema.minLength === 'number' && value.length < schema.minLength) {
            violations.push({ path, message: `shorter than minLength ${schema.minLength}` });
        }
        if (typeof schema.maxLength === 'number' && value.length > schema.maxLength) {
            violations.push({ path, message: `longer than maxLength ${schema.maxLength}` });
        }
    }

    if ((actualType === 'number' || actualType === 'integer') && typeof value === 'number') {
        if (typeof schema.minimum === 'number' && value < schema.minimum) {
            violations.push({ path, message: `below minimum ${schema.minimum}` });
        }
        if (typeof schema.maximum === 'number' && value > schema.maximum) {
            violations.push({ path, message: `above maximum ${schema.maximum}` });
        }
        if (typeof schema.exclusiveMinimum === 'number' && value <= schema.exclusiveMinimum) {
            violations.push({ path, message: `not above exclusiveMinimum ${schema.exclusiveMinimum}` });
        }
        if (typeof schema.exclusiveMaximum === 'number' && value >= schema.exclusiveMaximum) {
            violations.push({ path, message: `not below exclusiveMaximum ${schema.exclusiveMaximum}` });
        }
    }

    if (actualType === 'array' && Array.isArray(value)) {
        if (typeof schema.minItems === 'number' && value.length < schema.minItems) {
            violations.push({ path, message: `fewer than minItems ${schema.minItems}` });
        }
        if (typeof schema.maxItems === 'number' && value.length > schema.maxItems) {
            violations.push({ path, message: `more than maxItems ${schema.maxItems}` });
        }
        const items = schema.items;
        if (items && typeof items === 'object' && !Array.isArray(items)) {
            value.forEach((item, i) => {
                validateNode(item, items as Json, `${path}[${i}]`, root, violations, depth + 1);
            });
        }
    }

    if (actualType === 'object' && value !== null && typeof value === 'object') {
        const obj = value as Json;
        const properties = (schema.properties ?? {}) as Json;

        for (const name of (schema.required ?? []) as unknown[]) {
            const key = String(name);
            // Present-but-undefined counts as missing: `JSON.parse` never
            // produces it, but a hand-built object can.
            if (!(key in obj) || obj[key] === undefined) {
                violations.push({ path: join(path, key), message: 'required property is missing' });
            }
        }

        for (const [key, propSchema] of Object.entries(properties)) {
            if (!(key in obj) || obj[key] === undefined) continue;
            if (propSchema && typeof propSchema === 'object') {
                validateNode(obj[key], propSchema as Json, join(path, key), root, violations, depth + 1);
            }
        }

        if (schema.additionalProperties === false) {
            for (const key of Object.keys(obj)) {
                if (!(key in properties)) {
                    violations.push({
                        path: join(path, key),
                        message: 'unexpected property (additionalProperties is false)',
                    });
                }
            }
        }
    }
}

/** Structural equality for `enum`/`const` comparison. */
function deepEqual(a: unknown, b: unknown): boolean {
    if (a === b) return true;
    if (a === null || b === null || typeof a !== typeof b) return false;
    if (Array.isArray(a) && Array.isArray(b)) {
        return a.length === b.length && a.every((item, i) => deepEqual(item, b[i]));
    }
    if (typeof a === 'object' && typeof b === 'object') {
        const ka = Object.keys(a as Json);
        const kb = Object.keys(b as Json);
        return (
            ka.length === kb.length &&
            ka.every((k) => deepEqual((a as Json)[k], (b as Json)[k]))
        );
    }
    return false;
}

/**
 * Extract the first JSON value from a model's text response.
 *
 * Models under `prompt_instructed` enforcement routinely wrap JSON in a
 * ```json fence or a sentence of preamble, so a bare `JSON.parse` of the whole
 * response fails on output that is otherwise perfectly conformant. Brace
 * matching is string-aware, because a `}` inside a string value is not a
 * terminator.
 */
export function extractJson(text: string): unknown {
    const trimmed = text.trim();
    try {
        return JSON.parse(trimmed);
    } catch {
        // Fall through to fence/brace extraction.
    }

    const fenced = /```(?:json)?\s*([\s\S]*?)```/i.exec(trimmed);
    if (fenced?.[1]) {
        try {
            return JSON.parse(fenced[1].trim());
        } catch {
            // Fenced content was not valid JSON either.
        }
    }

    for (const [open, close] of [
        ['{', '}'],
        ['[', ']'],
    ] as const) {
        const start = trimmed.indexOf(open);
        if (start === -1) continue;
        let depth = 0;
        let inString = false;
        let escaped = false;
        for (let i = start; i < trimmed.length; i++) {
            const ch = trimmed[i];
            if (escaped) {
                escaped = false;
                continue;
            }
            if (ch === '\\') {
                escaped = true;
                continue;
            }
            if (ch === '"') {
                inString = !inString;
                continue;
            }
            if (inString) continue;
            if (ch === open) depth++;
            else if (ch === close) {
                depth--;
                if (depth === 0) {
                    try {
                        return JSON.parse(trimmed.slice(start, i + 1));
                    } catch {
                        break;
                    }
                }
            }
        }
    }

    throw new Error('Response did not contain parseable JSON');
}
