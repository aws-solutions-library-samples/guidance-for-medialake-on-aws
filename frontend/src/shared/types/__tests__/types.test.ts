/**
 * Architecture tests for frontend type conventions.
 *
 *   - Only one ApiResponse<T> definition exists (no duplicates)
 *   - No snake_case field names in frontend interface definitions
 */

import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const FRONTEND_SRC = path.resolve(__dirname, '../../..');

/**
 * Recursively find all .ts files under a directory, excluding node_modules,
 * __tests__, and .test. files.
 */
function findTypeFiles(dir: string, results: string[] = []): string[] {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'node_modules' || entry.name === '__tests__' || entry.name === 'test') {
        continue;
      }
      findTypeFiles(fullPath, results);
    } else if (
      entry.isFile() &&
      entry.name.endsWith('.ts') &&
      !entry.name.endsWith('.test.ts') &&
      !entry.name.endsWith('.spec.ts') &&
      !entry.name.endsWith('.d.ts')
    ) {
      results.push(fullPath);
    }
  }
  return results;
}

describe('Frontend Architecture', () => {
  // Walks every TS file under src — I/O-bound, so give it headroom when the
  // full suite runs in parallel and the default 5s budget gets starved.
  it(
    'test_no_duplicate_api_response_type — only one ApiResponse<T> definition exists',
    {
      timeout: 30_000,
    },
    () => {
      const allTsFiles = findTypeFiles(FRONTEND_SRC);
      const definitionPattern = /^\s*export\s+interface\s+ApiResponse\s*<\s*T\s*>/m;

      const filesWithDefinition: string[] = [];
      for (const filePath of allTsFiles) {
        const content = fs.readFileSync(filePath, 'utf-8');
        if (definitionPattern.test(content)) {
          filesWithDefinition.push(path.relative(FRONTEND_SRC, filePath));
        }
      }

      expect(filesWithDefinition.length).toBeGreaterThan(0);
      expect(
        filesWithDefinition,
        `ApiResponse<T> is defined in multiple files:\n${filesWithDefinition.map((f) => `  - ${f}`).join('\n')}`
      ).toHaveLength(1);
    }
  );

  it('test_no_snake_case_in_frontend_types — no underscore field names in interfaces', () => {
    // Scan type definition files for snake_case field names in interfaces
    const typeFilePaths = [
      ...findTypeFiles(path.join(FRONTEND_SRC, 'shared', 'types')),
      ...findTypeFiles(path.join(FRONTEND_SRC, 'shared', 'api')),
      ...findTypeFiles(path.join(FRONTEND_SRC, 'features')).filter(
        (f) => f.includes('/types/') || f.includes('/types.')
      ),
    ];

    // Match interface field declarations with underscores in the field name
    // Pattern: optional whitespace, field name with underscore, colon
    // Excludes: comments, string literals, type names (PascalCase_), generic params
    const snakeCaseFieldPattern = /^\s+(\w+_\w+)\s*[?:]?\s*:/gm;

    // Known exceptions: DLQ message types and pipeline variable types
    // that mirror backend snake_case DynamoDB attributes directly.
    // These should be migrated in a future cleanup pass.
    const allowedFields = new Set([
      'default_value',
      'variable_name',
      'message_id',
      'pipeline_id',
      'tenant_id',
      'original_payload',
      'error_history',
      'error_type',
      'error_message',
      'retry_count',
      'discard_reason',
      'created_at',
      'updated_at',
      // BlockPresentation (schema) mirrors the block routes' WIRE shape
      // verbatim: the domain record is an InternalModel (snake_case, no
      // aliases) and the routes serialize with convert_case=False, so these
      // ARE the JSON keys on the wire — a camelCase interface here would be a
      // lie the compiler enforces. Unlike the DLQ fields above, migrating
      // these means changing the block API's serialization, not this file.
      'plural_display_name',
      'list_columns',
      'facet_order',
      // The same record's display half: the one ordered list (state and job of each field)
      // and the unnamed-keys pick. A block read answers in these spellings.
      'field_display',
      'unnamed_keys',
    ]);

    // Canonical health-vocabulary VALUES, which appear as lookup-table keys
    // (`Record<Lifecycle, boolean>`, alias maps) rather than as DTO fields. The
    // regex below cannot tell an object-literal key from a field declaration.
    // Unlike `allowedFields`, these must NEVER be migrated to camelCase: they are
    // the shared `contracts/health/health-bands.json` wire values, identical in
    // Python and TypeScript, and renaming one here would silently fork the
    // vocabulary this contract exists to prevent.
    const vocabularyValues = new Set([
      'no_data',
      'not_deployed',
      'not_configured',
      // OpenTimelineIO's own member name for a TimeRange's start. `shared/types/ref.ts`
      // mirrors the OTIO shape the metadata plane injects on every segment row
      // (`contracts/events/common.defs.schema.json#/$defs/timeRange`), and the canonical
      // ref key is computed from it identically in Python and TypeScript — renaming it
      // here would fork the one contract this file exists to share.
      'start_time',
    ]);

    const violations: string[] = [];

    for (const filePath of typeFilePaths) {
      const content = fs.readFileSync(filePath, 'utf-8');
      const relPath = path.relative(FRONTEND_SRC, filePath);

      let match: RegExpExecArray | null;
      // Reset lastIndex for each file
      snakeCaseFieldPattern.lastIndex = 0;
      while ((match = snakeCaseFieldPattern.exec(content)) !== null) {
        const fieldName = match[1];
        // Skip if it's an allowed exception
        if (allowedFields.has(fieldName)) continue;
        if (vocabularyValues.has(fieldName)) continue;
        // Skip if it looks like a type parameter or mapped type key
        if (fieldName.startsWith('_') || fieldName === fieldName.toUpperCase()) continue;

        violations.push(`${relPath}: ${fieldName}`);
      }
    }

    expect(
      violations,
      `${violations.length} snake_case field(s) found in frontend type files:\n${violations.map((v) => `  - ${v}`).join('\n')}`
    ).toHaveLength(0);
  });
});
