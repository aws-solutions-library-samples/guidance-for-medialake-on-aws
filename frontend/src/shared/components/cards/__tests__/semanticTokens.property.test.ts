/**
 * Property Test — Semantic token compliance
 *
 * Semantic token compliance
 *
 * For any card component file in the Card_System, all color references
 * shall use semantic CSS custom properties (--card-*, --entity-*, --color-*,
 * --surface-*). No hardcoded hex or rgb color values shall appear in
 * component source.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import * as fs from 'fs';
import * as path from 'path';

// Helpers

const CARDS_DIR = path.resolve(import.meta.dirname, '..');

/**
 * Recursively collect all .tsx component files from the cards directory,
 * excluding test files, type files, constant files, index barrels, and tokens.
 */
function collectComponentFiles(dir: string): string[] {
  const results: string[] = [];
  const entries = fs.readdirSync(dir, { withFileTypes: true });

  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);

    if (entry.isDirectory()) {
      // Skip __tests__ and hooks directories
      if (entry.name === '__tests__' || entry.name === 'node_modules') continue;
      results.push(...collectComponentFiles(fullPath));
    } else if (entry.isFile() && entry.name.endsWith('.tsx')) {
      // Skip test files, type files, and barrel exports
      if (
        entry.name.includes('.test.') ||
        entry.name.includes('.property.') ||
        entry.name === 'index.tsx'
      ) {
        continue;
      }
      results.push(fullPath);
    }
  }

  return results;
}

/**
 * Regex patterns that detect hardcoded color values in source code.
 * We look for hex colors (#xxx, #xxxxxx, #xxxxxxxx) and rgb/rgba() calls
 * that appear in JSX/TSX style contexts (className strings, style objects).
 *
 * We exclude:
 * - Comments (lines starting with // or * )
 * - Import statements
 * - CSS custom property definitions (var(--...))
 * - Tailwind classes that use semantic tokens (e.g., text-text, bg-surface)
 * - String literals used as data attributes or test IDs
 */
const HARDCODED_HEX_PATTERN = /#(?:[0-9a-fA-F]{3,4}){1,2}\b/;
const HARDCODED_RGB_PATTERN = /\brgba?\s*\(\s*\d/;

/** Lines that are allowed to contain color values */
function isExemptLine(line: string): boolean {
  const trimmed = line.trim();

  // Comments
  if (trimmed.startsWith('//') || trimmed.startsWith('*') || trimmed.startsWith('/*')) {
    return true;
  }

  // Import statements
  if (trimmed.startsWith('import ')) return true;

  // CSS variable references (var(--...)) are allowed
  if (trimmed.includes('var(--')) return true;

  // Console/logger lines
  if (trimmed.includes('logger.') || trimmed.includes('console.')) return true;

  // Type annotations and interfaces
  if (
    trimmed.startsWith('type ') ||
    trimmed.startsWith('interface ') ||
    trimmed.startsWith('export type') ||
    trimmed.startsWith('export interface')
  ) {
    return true;
  }

  return false;
}

/**
 * Check a single source line for hardcoded color values.
 * Returns violations found.
 */
function findColorViolations(
  line: string,
  lineNumber: number,
  filePath: string
): Array<{ file: string; line: number; match: string }> {
  const violations: Array<{ file: string; line: number; match: string }> = [];

  if (isExemptLine(line)) return violations;

  // Check for hardcoded hex colors
  const hexMatches = line.match(new RegExp(HARDCODED_HEX_PATTERN, 'g'));
  if (hexMatches) {
    for (const match of hexMatches) {
      violations.push({
        file: path.relative(CARDS_DIR, filePath),
        line: lineNumber,
        match,
      });
    }
  }

  // Check for hardcoded rgb/rgba
  const rgbMatches = line.match(new RegExp(HARDCODED_RGB_PATTERN, 'g'));
  if (rgbMatches) {
    for (const match of rgbMatches) {
      violations.push({
        file: path.relative(CARDS_DIR, filePath),
        line: lineNumber,
        match,
      });
    }
  }

  return violations;
}

// Semantic token compliance

describe('Semantic token compliance', () => {
  const componentFiles = collectComponentFiles(CARDS_DIR);

  // Ensure we actually found component files to test
  it('should find card component files to test', () => {
    expect(componentFiles.length).toBeGreaterThan(0);
  });

  /**
   * For any card component file, no hardcoded hex or rgb color values
   * shall appear in the component source.
   */
  it('no card component file contains hardcoded hex or rgb color values', () => {
    const fileArb = fc.constantFrom(...componentFiles);

    fc.assert(
      fc.property(fileArb, (filePath) => {
        const content = fs.readFileSync(filePath, 'utf-8');
        const lines = content.split('\n');
        const allViolations: Array<{ file: string; line: number; match: string }> = [];

        lines.forEach((line, idx) => {
          const violations = findColorViolations(line, idx + 1, filePath);
          allViolations.push(...violations);
        });

        if (allViolations.length > 0) {
          const summary = allViolations.map((v) => `  ${v.file}:${v.line} → ${v.match}`).join('\n');
          expect.fail(`Found ${allViolations.length} hardcoded color value(s):\n${summary}`);
        }
      }),
      { numRuns: 100 }
    );
  });
});
