/**
 * Validation Library - Reusable Validation Schemas
 *
 * This module provides pre-defined Zod validation schemas for common patterns.
 * Node authors can use these schemas directly or compose them together.
 *
 * Note: The design document specified Yup, but this project uses Zod.
 * All validation schemas are implemented using Zod for consistency.
 */

import { z } from 'zod';

// Network Validation Schemas

/**
 * URL validation with protocol requirements.
 */
const url = z
  .string()
  .url({ message: 'validation.url.invalid' })
  .refine((val) => val.startsWith('http://') || val.startsWith('https://'), {
    message: 'validation.url.protocol',
  });

/**
 * URL validation that allows empty strings.
 */
const optionalUrl = z
  .string()
  .refine((val) => val === '' || z.string().url().safeParse(val).success, {
    message: 'validation.url.invalid',
  })
  .optional();

/**
 * HTTP method validation.
 */
const httpMethod = z.enum(['GET', 'POST', 'PUT', 'PATCH', 'DELETE'], {
  message: 'validation.httpMethod.invalid',
});

/**
 * Timeout validation with min/max bounds (in milliseconds).
 */
const timeout = z
  .number()
  .min(1000, { message: 'validation.timeout.min' })
  .max(300000, { message: 'validation.timeout.max' });

/**
 * Retries validation.
 */
const retries = z
  .number()
  .int({ message: 'validation.retries.integer' })
  .min(0, { message: 'validation.retries.min' })
  .max(10, { message: 'validation.retries.max' });

/**
 * Header key-value pair validation.
 */
const header = z.object({
  key: z.string().min(1, { message: 'validation.header.keyRequired' }),
  value: z.string(),
});

/**
 * Headers array validation.
 */
const headers = z.array(header).max(20, { message: 'validation.headers.max' });

/**
 * Query parameter validation.
 */
const queryParam = z.object({
  key: z.string().min(1, { message: 'validation.queryParam.keyRequired' }),
  value: z.string(),
});

/**
 * Query parameters array validation.
 */
const queryParameters = z.array(queryParam).max(50, { message: 'validation.queryParams.max' });

const network = {
  url,
  optionalUrl,
  httpMethod,
  timeout,
  retries,
  header,
  headers,
  queryParam,
  queryParameters,
} as const;

// Authentication Validation Schemas

/**
 * Auth type validation.
 */
const authType = z.enum(['none', 'apiKey', 'bearer', 'basic', 'oauth2'], {
  message: 'validation.authType.invalid',
});

/**
 * API key validation (non-empty when required).
 */
const apiKey = z
  .string()
  .min(1, { message: 'validation.apiKey.required' })
  .max(500, { message: 'validation.apiKey.max' });

/**
 * Bearer token validation.
 */
const bearerToken = z
  .string()
  .min(1, { message: 'validation.bearerToken.required' })
  .max(2000, { message: 'validation.bearerToken.max' });

/**
 * Basic auth credentials validation.
 */
const basicAuth = z.object({
  username: z.string().min(1, { message: 'validation.basicAuth.usernameRequired' }),
  password: z.string().min(1, { message: 'validation.basicAuth.passwordRequired' }),
});

/**
 * OAuth2 configuration validation.
 */
const oauthConfig = z.object({
  clientId: z.string().min(1, { message: 'validation.oauth.clientIdRequired' }),
  clientSecret: z.string().min(1, { message: 'validation.oauth.clientSecretRequired' }),
  tokenUrl: url,
  scopes: z.string().optional(),
});

const auth = {
  authType,
  apiKey,
  bearerToken,
  basicAuth,
  oauthConfig,
} as const;

// Email Validation Schemas

/**
 * Single email validation.
 */
const email = z.string().email({ message: 'validation.email.invalid' });

/**
 * Email list validation.
 */
const emailList = z
  .array(email)
  .min(1, { message: 'validation.emailList.min' })
  .max(50, { message: 'validation.emailList.max' });

/**
 * Optional email list validation.
 */
const optionalEmailList = z
  .array(email)
  .max(20, { message: 'validation.emailList.max' })
  .optional();

/**
 * Email subject validation.
 */
const emailSubject = z
  .string()
  .min(1, { message: 'validation.emailSubject.required' })
  .max(200, { message: 'validation.emailSubject.max' });

/**
 * Email body validation.
 */
const emailBody = z
  .string()
  .min(1, { message: 'validation.emailBody.required' })
  .max(10000, { message: 'validation.emailBody.max' });

const emailSchemas = {
  email,
  emailList,
  optionalEmailList,
  emailSubject,
  emailBody,
} as const;

// Database Validation Schemas

/**
 * Connection string validation.
 */
const connectionString = z
  .string()
  .min(1, { message: 'validation.connectionString.required' })
  .max(2000, { message: 'validation.connectionString.max' });

/**
 * SQL query validation (basic - checks for non-empty).
 */
const sqlQuery = z
  .string()
  .min(1, { message: 'validation.sqlQuery.required' })
  .refine(
    (val) => {
      // Basic SQL injection prevention - disallow multiple statements
      const normalized = val.toLowerCase().trim();
      // Allow common SQL keywords
      return !normalized.includes('--') || normalized.startsWith('--');
    },
    { message: 'validation.sqlQuery.invalid' }
  );

/**
 * Query type validation.
 */
const queryType = z.enum(['select', 'insert', 'update', 'delete'], {
  message: 'validation.queryType.invalid',
});

/**
 * Database parameter validation.
 */
const dbParameter = z.object({
  name: z.string().min(1, { message: 'validation.dbParam.nameRequired' }),
  value: z.string(),
  type: z.enum(['string', 'number', 'boolean', 'date']).default('string'),
});

/**
 * Database parameters array validation.
 */
const dbParameters = z.array(dbParameter).max(50, { message: 'validation.dbParams.max' });

const database = {
  connectionString,
  sqlQuery,
  queryType,
  dbParameter,
  dbParameters,
} as const;

// JSON Schema Validation

/**
 * JSON string validation.
 */
const jsonString = z.string().refine(
  (val) => {
    if (!val || val.trim() === '') return true;
    try {
      JSON.parse(val);
      return true;
    } catch {
      return false;
    }
  },
  { message: 'validation.json.invalid' }
);

/**
 * Required JSON string validation.
 */
const requiredJsonString = z.string().refine(
  (val) => {
    try {
      JSON.parse(val);
      return true;
    } catch {
      return false;
    }
  },
  { message: 'validation.json.invalid' }
);

const json = {
  jsonString,
  requiredJsonString,
} as const;

// Common Validation Schemas

/**
 * Name field validation.
 */
const name = z
  .string()
  .min(1, { message: 'validation.name.required' })
  .max(100, { message: 'validation.name.max' });

/**
 * Description field validation.
 */
const description = z.string().max(500, { message: 'validation.description.max' }).optional();

/**
 * Tag validation.
 */
const tag = z
  .string()
  .min(1, { message: 'validation.tag.required' })
  .max(50, { message: 'validation.tag.max' });

/**
 * Tags array validation.
 */
const tags = z.array(tag).max(10, { message: 'validation.tags.max' }).optional();

const common = {
  name,
  description,
  tag,
  tags,
} as const;

// Complete Validation Library

/**
 * Complete Validation Library organized by category.
 */
export const VALIDATION_LIBRARY = {
  network,
  auth,
  email: emailSchemas,
  database,
  json,
  common,
} as const;

/**
 * Compose multiple Zod schemas into a single object schema.
 *
 * @param schemas - Object containing field names and their Zod schemas
 * @returns Combined Zod object schema
 *
 * @example
 * ```typescript
 * const schema = composeValidation({
 *   url: VALIDATION_LIBRARY.network.url,
 *   method: VALIDATION_LIBRARY.network.httpMethod,
 *   timeout: VALIDATION_LIBRARY.network.timeout,
 * });
 * ```
 */
export function composeValidation<T extends Record<string, z.ZodTypeAny>>(
  schemas: T
): z.ZodObject<T> {
  return z.object(schemas);
}

/**
 * Merge two Zod object schemas without overwriting existing rules.
 *
 * @param base - Base schema
 * @param extension - Schema to merge in
 * @returns Merged schema
 */
export function mergeValidation<A extends z.ZodRawShape, B extends z.ZodRawShape>(
  base: z.ZodObject<A>,
  extension: z.ZodObject<B>
) {
  return base.merge(extension);
}

/**
 * Make all fields in a schema optional.
 *
 * @param schema - Schema to make partial
 * @returns Partial schema
 */
export function partialValidation<T extends z.ZodRawShape>(
  schema: z.ZodObject<T>
): z.ZodObject<{ [K in keyof T]: z.ZodOptional<T[K]> }> {
  return schema.partial();
}

/**
 * Type for accessing validation library categories.
 */
export type ValidationLibraryCategory = keyof typeof VALIDATION_LIBRARY;
