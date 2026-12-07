/**
 * JSON Schema (draft-07) to Zod Runtime Converter
 *
 * Converts a JSON Schema object into a Zod validation schema at runtime.
 * Used by the node settings panel to validate node configurations on the frontend,
 * matching the backend's jsonschema.Draft7Validator behavior.
 */

import { z } from 'zod';

/**
 * Preprocess helper: object fields are sometimes persisted/served as JSON
 * strings (e.g. a preset `input_template` round-tripped through the API).
 * Parse a string into an object before validation; leave non-strings as-is.
 */
const parseJsonObject = (val: unknown): unknown => {
  if (typeof val === 'string') {
    try {
      return JSON.parse(val);
    } catch {
      return val;
    }
  }
  return val;
};

/**
 * Preprocess helper: DynamoDB Numbers are serialized by the API as strings
 * (e.g. `"3600"`), so number/integer fields must coerce numeric strings to
 * numbers before validation — otherwise a preset like the external-sfn-step
 * `timeout_seconds` reports "1 validation error(s)".
 */
const coerceNumeric = (val: unknown): unknown => {
  if (typeof val === 'string' && val.trim() !== '' && !Number.isNaN(Number(val))) {
    return Number(val);
  }
  return val;
};

/**
 * Minimal JSON Schema (draft-07) type covering the subset we convert.
 */
export interface JSONSchema7 {
  type?: string;
  properties?: Record<string, JSONSchema7>;
  required?: string[];
  enum?: unknown[];
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  minimum?: number;
  maximum?: number;
  items?: JSONSchema7;
  maxItems?: number;
}

/**
 * Convert a JSON Schema (draft-07) object into a Zod schema at runtime.
 *
 * Handles: object, string, number, integer, boolean, array.
 * Falls back to z.any() for unrecognized types.
 */
export function jsonSchemaToZod(schema: JSONSchema7): z.ZodTypeAny {
  switch (schema.type) {
    case 'object':
      return convertObject(schema);
    case 'string':
      return convertString(schema);
    case 'number':
      return convertNumber(schema);
    case 'integer':
      return convertInteger(schema);
    case 'boolean':
      return z.boolean();
    case 'array':
      return convertArray(schema);
    default:
      return z.any();
  }
}

function convertObject(schema: JSONSchema7): z.ZodTypeAny {
  const shape: Record<string, z.ZodTypeAny> = {};
  const requiredFields = new Set(schema.required ?? []);

  if (schema.properties) {
    for (const [key, propSchema] of Object.entries(schema.properties)) {
      const fieldSchema = jsonSchemaToZod(propSchema);
      shape[key] = requiredFields.has(key) ? fieldSchema : fieldSchema.optional();
    }
  }

  // Free-form objects (additionalProperties, no declared shape) accept any
  // parsed object — `z.any()` keeps their user keys intact (Zod 4 removed the
  // single-arg `z.record`/`.passthrough()` forms that broke parsing here).
  // Object values may also arrive as JSON strings, so parse them first.
  const objectSchema =
    schema.properties && Object.keys(schema.properties).length > 0 ? z.object(shape) : z.any();

  return z.preprocess(parseJsonObject, objectSchema);
}

function convertString(schema: JSONSchema7): z.ZodTypeAny {
  if (schema.enum && schema.enum.length > 0) {
    const values = schema.enum as [string, ...string[]];
    return z.enum(values);
  }

  let s = z.string();

  if (schema.minLength !== undefined) {
    s = s.min(schema.minLength);
  }
  if (schema.maxLength !== undefined) {
    s = s.max(schema.maxLength);
  }
  if (schema.pattern !== undefined) {
    s = s.regex(new RegExp(schema.pattern));
  }

  return s;
}

function convertNumber(schema: JSONSchema7): z.ZodTypeAny {
  let n = z.number();

  if (schema.minimum !== undefined) {
    n = n.min(schema.minimum);
  }
  if (schema.maximum !== undefined) {
    n = n.max(schema.maximum);
  }

  return z.preprocess(coerceNumeric, n);
}

function convertInteger(schema: JSONSchema7): z.ZodTypeAny {
  let n = z.number().int();

  if (schema.minimum !== undefined) {
    n = n.min(schema.minimum);
  }
  if (schema.maximum !== undefined) {
    n = n.max(schema.maximum);
  }

  return z.preprocess(coerceNumeric, n);
}

function convertArray(schema: JSONSchema7): z.ZodTypeAny {
  const itemSchema = schema.items ? jsonSchemaToZod(schema.items) : z.any();
  let arr = z.array(itemSchema);

  if (schema.maxItems !== undefined) {
    arr = arr.max(schema.maxItems);
  }

  return arr;
}
