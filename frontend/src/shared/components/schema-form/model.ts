/**
 * Pure helpers behind `SchemaForm`: defaults, paths and client-side validation of a compiled
 * JSON Schema (the subset the form can render). The server stays the authority: this only
 * tells the user about the obvious problems before a round trip.
 */

export type JsonSchema = {
  type?: string | string[];
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
  items?: JsonSchema;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  multipleOf?: number;
  minLength?: number;
  maxLength?: number;
  minItems?: number;
  maxItems?: number;
  pattern?: string;
  format?: string;
  [key: string]: unknown;
};

export type FieldKind = 'string' | 'number' | 'integer' | 'boolean' | 'object' | 'array' | 'enum';

/** The one type a schema node declares; a `["string","null"]` union reads as `string`. */
export function schemaType(schema: JsonSchema): string | undefined {
  const { type } = schema;
  if (Array.isArray(type)) return type.find((entry) => entry !== 'null');
  if (type) return type;
  if (schema.properties) return 'object';
  if (schema.items) return 'array';
  return undefined;
}

/** How a node is rendered. `undefined` means the form cannot render it. */
export function fieldKind(schema: JsonSchema): FieldKind | undefined {
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return 'enum';
  const type = schemaType(schema);
  if (
    type === 'string' ||
    type === 'number' ||
    type === 'integer' ||
    type === 'boolean' ||
    type === 'object' ||
    type === 'array'
  ) {
    return type;
  }
  return undefined;
}

/** True for the node kinds an array may hold (`items`): primitives and enums. */
export function isPrimitiveItems(items: JsonSchema | undefined): items is JsonSchema {
  if (!items) return false;
  const kind = fieldKind(items);
  return kind === 'string' || kind === 'number' || kind === 'integer' || kind === 'enum';
}

export const childPath = (parent: string, key: string): string =>
  parent ? `${parent}.${key}` : key;
export const itemPath = (parent: string, index: number): string => `${parent}[${index}]`;

/** `a/b/0` (the API's error path) to the form's `a.b[0]`. */
export function pointerToPath(pointer: string): string {
  return pointer
    .split('/')
    .filter((part) => part !== '')
    .reduce((path, part) => (/^\d+$/.test(part) ? `${path}[${part}]` : childPath(path, part)), '');
}

/** The schema's own default, or an empty value of the node's kind (objects are built). */
export function defaultValue(schema: JsonSchema): unknown {
  if (schema.default !== undefined) return structuredClone(schema.default);
  const kind = fieldKind(schema);
  if (kind === 'object') return defaultObject(schema);
  if (kind === 'array') return [];
  if (kind === 'boolean') return false;
  return undefined;
}

/** An object with every property that has a default, or is a nested required object. */
export function defaultObject(schema: JsonSchema): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const [key, child] of Object.entries(schema.properties ?? {})) {
    const value = defaultValue(child);
    if (value === undefined) continue;
    if (child.default === undefined && fieldKind(child) === 'boolean') continue;
    result[key] = value;
  }
  return result;
}

/** Existing metadata with the schema defaults filled in where the value is missing. */
export function withDefaults(schema: JsonSchema, value: unknown): Record<string, unknown> {
  const base = defaultObject(schema);
  if (!value || typeof value !== 'object' || Array.isArray(value)) return base;
  return { ...base, ...(value as Record<string, unknown>) };
}

type Translate = (key: string, params?: Record<string, unknown>) => string;

function isEmpty(value: unknown): boolean {
  return value === undefined || value === null || value === '';
}

function checkLeaf(
  schema: JsonSchema,
  value: unknown,
  path: string,
  errors: Record<string, string>,
  t: Translate
): void {
  const kind = fieldKind(schema);
  if (kind === 'enum') {
    if (!schema.enum?.some((option) => option === value)) {
      errors[path] = t('SCHEMA_FORM.ERRORS.ENUM');
    }
    return;
  }
  if (kind === 'string') {
    if (typeof value !== 'string') {
      errors[path] = t('SCHEMA_FORM.ERRORS.TYPE_STRING');
      return;
    }
    if (schema.minLength !== undefined && value.length < schema.minLength) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MIN_LENGTH', { count: schema.minLength });
    } else if (schema.maxLength !== undefined && value.length > schema.maxLength) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MAX_LENGTH', { count: schema.maxLength });
    } else if (schema.pattern) {
      try {
        if (!new RegExp(schema.pattern, 'u').test(value)) {
          errors[path] = t('SCHEMA_FORM.ERRORS.PATTERN', { pattern: schema.pattern });
        }
      } catch {
        // An unusable pattern is the schema's fault; the server decides.
      }
    }
    return;
  }
  if (kind === 'number' || kind === 'integer') {
    if (typeof value !== 'number' || Number.isNaN(value)) {
      errors[path] = t('SCHEMA_FORM.ERRORS.TYPE_NUMBER');
    } else if (kind === 'integer' && !Number.isInteger(value)) {
      errors[path] = t('SCHEMA_FORM.ERRORS.TYPE_INTEGER');
    } else if (schema.minimum !== undefined && value < schema.minimum) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MINIMUM', { value: schema.minimum });
    } else if (schema.maximum !== undefined && value > schema.maximum) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MAXIMUM', { value: schema.maximum });
    }
  }
}

function walk(
  schema: JsonSchema,
  value: unknown,
  path: string,
  errors: Record<string, string>,
  t: Translate
): void {
  const kind = fieldKind(schema);
  if (kind === 'object') {
    const record =
      value && typeof value === 'object' && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : {};
    for (const key of schema.required ?? []) {
      if (
        isEmpty(record[key]) &&
        schema.properties?.[key] &&
        fieldKind(schema.properties[key]) !== 'boolean'
      ) {
        errors[childPath(path, key)] = t('SCHEMA_FORM.ERRORS.REQUIRED');
      }
    }
    for (const [key, child] of Object.entries(schema.properties ?? {})) {
      const childValue = record[key];
      if (isEmpty(childValue) && !(child.type === 'array' || fieldKind(child) === 'array'))
        continue;
      walk(child, childValue, childPath(path, key), errors, t);
    }
    return;
  }
  if (kind === 'array') {
    const list = Array.isArray(value) ? value : [];
    if (schema.minItems !== undefined && list.length < schema.minItems) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MIN_ITEMS', { count: schema.minItems });
    } else if (schema.maxItems !== undefined && list.length > schema.maxItems) {
      errors[path] = t('SCHEMA_FORM.ERRORS.MAX_ITEMS', { count: schema.maxItems });
    }
    if (isPrimitiveItems(schema.items)) {
      list.forEach((entry, index) => {
        if (isEmpty(entry)) {
          errors[itemPath(path, index)] = t('SCHEMA_FORM.ERRORS.REQUIRED');
        } else {
          checkLeaf(schema.items as JsonSchema, entry, itemPath(path, index), errors, t);
        }
      });
    }
    return;
  }
  if (kind) checkLeaf(schema, value, path, errors, t);
}

/** Problems found in `value`, keyed by field path (`a.b[0]`), with translated messages. */
export function validateSchemaValue(
  schema: JsonSchema,
  value: unknown,
  t: Translate
): Record<string, string> {
  const errors: Record<string, string> = {};
  walk(schema, value, '', errors, t);
  return errors;
}

/** Drop keys whose value is empty so an untouched optional field is not sent as `""`. */
export function pruneEmpty(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(pruneEmpty);
  if (value && typeof value === 'object') {
    const result: Record<string, unknown> = {};
    for (const [key, entry] of Object.entries(value)) {
      if (isEmpty(entry)) continue;
      result[key] = pruneEmpty(entry);
    }
    return result;
  }
  return value;
}
