/**
 * Path Template Parser and Resolver
 *
 * Utilities for parsing and resolving dynamic path templates with parameters.
 * Supports templates like "/chats/{sessionId}/messages/{messageId}".
 */

import type { PathTemplate, PathParams, PathSegment, ParsedPathTemplate } from './types';

// Path Template Parsing

/**
 * Parse a path template string into segments
 *
 * Extracts static and dynamic (parameter) segments from a path template.
 * Parameters are denoted by curly braces: {paramName}
 *
 * @param template - Path template string (e.g., "/chats/{sessionId}/messages")
 * @returns Parsed template with segments and parameter list
 *
 * @example
 * ```ts
 * const parsed = parsePath("/chats/{sessionId}/messages/{messageId}");
 * // Returns:
 * // {
 * //   template: "/chats/{sessionId}/messages/{messageId}",
 * //   segments: [
 * //     { type: "static", value: "/chats/" },
 * //     { type: "param", name: "sessionId", required: true },
 * //     { type: "static", value: "/messages/" },
 * //     { type: "param", name: "messageId", required: true }
 * //   ],
 * //   params: ["sessionId", "messageId"]
 * // }
 * ```
 */
export function parsePath(template: string): ParsedPathTemplate {
  const segments: PathSegment[] = [];
  const params: string[] = [];
  let current = '';
  let inParam = false;
  let paramName = '';

  for (let i = 0; i < template.length; i++) {
    const char = template[i];

    if (char === '{') {
      // Start of parameter
      if (current) {
        segments.push({ type: 'static', value: current });
        current = '';
      }
      inParam = true;
      paramName = '';
    } else if (char === '}') {
      // End of parameter
      if (!inParam) {
        throw new Error(`Invalid path template: unexpected '}' at position ${i}`);
      }
      if (!paramName) {
        throw new Error(`Invalid path template: empty parameter name at position ${i}`);
      }
      segments.push({ type: 'param', name: paramName, required: true });
      params.push(paramName);
      inParam = false;
      paramName = '';
    } else if (inParam) {
      // Inside parameter name
      paramName += char;
    } else {
      // Static content
      current += char;
    }
  }

  // Handle remaining static content
  if (current) {
    segments.push({ type: 'static', value: current });
  }

  // Validate no unclosed parameters
  if (inParam) {
    throw new Error(`Invalid path template: unclosed parameter at end of template`);
  }

  return {
    template,
    segments,
    params,
  };
}

// Path Template Resolution

/**
 * Resolve a path template with parameters
 *
 * Interpolates parameter values into a path template.
 * The template can be a string or a function.
 *
 * @param template - Path template (string or function)
 * @param params - Parameter values to interpolate
 * @returns Resolved path string
 * @throws Error if required parameters are missing or template is invalid
 *
 * @example
 * ```ts
 * // String template
 * const path1 = resolvePath("/chats/{sessionId}/messages", { sessionId: "123" });
 * // Returns: "/chats/123/messages"
 *
 * // Function template
 * const template = (p: PathParams) => `/models/${p.provider}/${p.modelId}`;
 * const path2 = resolvePath(template, { provider: "openai", modelId: "gpt-4" });
 * // Returns: "/models/openai/gpt-4"
 * ```
 */
export function resolvePath(template: PathTemplate, params: PathParams): string {
  // If template is a function, call it directly
  if (typeof template === 'function') {
    const result = template(params);
    if (typeof result !== 'string') {
      throw new Error('Path template function must return a string');
    }
    return result;
  }

  // Parse string template
  const parsed = parsePath(template);

  // Validate required parameters
  validatePathParams(parsed.params, params);

  // Build resolved path
  let resolved = '';
  for (const segment of parsed.segments) {
    if (segment.type === 'static') {
      resolved += segment.value;
    } else {
      const value = params[segment.name];
      if (value === undefined || value === null) {
        throw new Error(`Missing required parameter: ${segment.name} in template: ${template}`);
      }
      resolved += String(value);
    }
  }

  return resolved;
}

// Parameter Validation

/**
 * Validate that all required path parameters are provided
 *
 * Checks that each required parameter has a non-null, non-undefined value.
 *
 * @param required - List of required parameter names
 * @param provided - Object containing provided parameter values
 * @throws Error if any required parameter is missing or invalid
 *
 * @example
 * ```ts
 * // Valid
 * validatePathParams(["sessionId"], { sessionId: "123" });
 *
 * // Throws error
 * validatePathParams(["sessionId", "messageId"], { sessionId: "123" });
 * // Error: Missing required path parameters: messageId
 * ```
 */
export function validatePathParams(required: string[], provided: PathParams): void {
  const missing: string[] = [];

  for (const param of required) {
    const value = provided[param];
    if (value === undefined || value === null || value === '') {
      missing.push(param);
    }
  }

  if (missing.length > 0) {
    throw new Error(
      `Missing required path parameters: ${missing.join(', ')}. ` +
        `Required: [${required.join(', ')}], ` +
        `Provided: [${Object.keys(provided).join(', ')}]`
    );
  }
}

// Utility Functions

/**
 * Extract parameter names from a path template
 *
 * Convenience function to get the list of parameters without full parsing.
 *
 * @param template - Path template string
 * @returns Array of parameter names
 *
 * @example
 * ```ts
 * const params = extractParams("/chats/{sessionId}/messages/{messageId}");
 * // Returns: ["sessionId", "messageId"]
 * ```
 */
export function extractParams(template: string): string[] {
  const parsed = parsePath(template);
  return parsed.params;
}

/**
 * Check if a path template has dynamic parameters
 *
 * @param template - Path template string
 * @returns True if template contains parameters, false otherwise
 *
 * @example
 * ```ts
 * hasParams("/assets"); // false
 * hasParams("/assets/{id}"); // true
 * ```
 */
export function hasParams(template: string): boolean {
  return template.includes('{') && template.includes('}');
}

/**
 * Build a path with optional parameters
 *
 * Similar to resolvePath but allows missing parameters (returns undefined if any required param is missing).
 * Useful for conditional path building in UI components.
 *
 * @param template - Path template string
 * @param params - Parameter values (may be incomplete)
 * @returns Resolved path or undefined if required params are missing
 *
 * @example
 * ```ts
 * buildPath("/chats/{sessionId}", { sessionId: "123" }); // "/chats/123"
 * buildPath("/chats/{sessionId}", {}); // undefined
 * buildPath("/assets", {}); // "/assets"
 * ```
 */
export function buildPath(template: string, params: PathParams): string | undefined {
  try {
    return resolvePath(template, params);
  } catch {
    return undefined;
  }
}

/**
 * Normalize a path by removing duplicate slashes and trailing slash
 *
 * @param path - Path to normalize
 * @returns Normalized path
 *
 * @example
 * ```ts
 * normalizePath("/chats//123/"); // "/chats/123"
 * normalizePath("chats/123"); // "/chats/123"
 * ```
 */
export function normalizePath(path: string): string {
  // Remove duplicate slashes
  let normalized = path.replace(/\/+/g, '/');

  // Ensure leading slash
  if (!normalized.startsWith('/')) {
    normalized = '/' + normalized;
  }

  // Remove trailing slash (except for root)
  if (normalized.length > 1 && normalized.endsWith('/')) {
    normalized = normalized.slice(0, -1);
  }

  return normalized;
}
