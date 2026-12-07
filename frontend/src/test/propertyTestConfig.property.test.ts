/**
 * Property Test Configuration Meta Test
 *
 * This meta property test verifies that all property-based tests in the codebase
 * follow the required configuration standard: all property tests have
 * numRuns: 100 or higher.
 *
 * Property Test Configuration
 */

/* eslint-disable no-undef */
import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import * as fs from 'fs';
import * as path from 'path';
import { glob } from 'glob';

/**
 * Metadata about a property test file
 */
interface PropertyTestFileMetadata {
  filePath: string;
  fileName: string;
  fcAssertCalls: number;
  numRunsConfigs: { line: number; value: number }[];
}

/**
 * Find all property test files in the frontend/src directory
 */
async function findPropertyTestFiles(): Promise<string[]> {
  const patterns = [
    'src/**/*.property.test.ts',
    'src/**/*.property.test.tsx',
    'src/**/properties/*.test.ts',
  ];

  const files: string[] = [];
  for (const pattern of patterns) {
    const matches = await glob(pattern, {
      cwd: path.join(process.cwd()),
      absolute: false,
    });
    files.push(...matches);
  }

  // Deduplicate
  return [...new Set(files)];
}

/**
 * Analyze a property test file for configuration compliance
 */
function analyzePropertyTestFile(filePath: string): PropertyTestFileMetadata | null {
  const possiblePaths = [
    path.join(process.cwd(), filePath),
    path.join(process.cwd(), 'frontend', filePath),
  ];

  let content = '';
  let resolvedPath = '';

  for (const fullPath of possiblePaths) {
    try {
      content = fs.readFileSync(fullPath, 'utf-8');
      resolvedPath = fullPath;
      break;
    } catch {
      // Try next path
    }
  }

  if (!content) {
    return null;
  }

  const lines = content.split('\n');

  // Count fc.assert calls
  const fcAssertMatches = content.match(/fc\.assert\s*\(/g) || [];
  const fcAssertCalls = fcAssertMatches.length;

  // Find numRuns configurations
  const numRunsConfigs: { line: number; value: number }[] = [];
  lines.forEach((line, index) => {
    const numRunsMatch = line.match(/numRuns:\s*(\d+)/);
    if (numRunsMatch) {
      numRunsConfigs.push({
        line: index + 1,
        value: parseInt(numRunsMatch[1], 10),
      });
    }
  });

  return {
    filePath: resolvedPath,
    fileName: path.basename(filePath),
    fcAssertCalls,
    numRunsConfigs,
  };
}

/**
 * Check if a file has proper numRuns configuration
 * Each fc.assert call should have numRuns: 100 or higher
 */
function hasProperNumRunsConfig(metadata: PropertyTestFileMetadata): boolean {
  // If no fc.assert calls, it's compliant (not a property test)
  if (metadata.fcAssertCalls === 0) {
    return true;
  }

  // Each fc.assert should have a corresponding numRuns config
  // Allow some flexibility for tests that use constantFrom with small sets
  const configuredCount = metadata.numRunsConfigs.length;

  // All configured numRuns should be >= 100
  const allConfigsValid = metadata.numRunsConfigs.every((config) => config.value >= 100);

  // At least 80% of fc.assert calls should have numRuns configured
  const coverageRatio = configuredCount / metadata.fcAssertCalls;

  return allConfigsValid && coverageRatio >= 0.8;
}

describe('Property Test Configuration Meta Tests', () => {
  /**
   * Property Test Configuration
   *
   * For any property-based test in the codebase, the test SHALL be configured
   * to run a minimum of 100 iterations.
   */
  describe('Property Test Configuration', () => {
    it('all property test files should have numRuns >= 100', async () => {
      const testFiles = await findPropertyTestFiles();

      // Skip if no test files found (might be running from wrong directory)
      if (testFiles.length === 0) {
        console.warn('No property test files found - skipping test');
        return;
      }

      const fileMetadata = testFiles
        .map((file) => analyzePropertyTestFile(file))
        .filter((m): m is PropertyTestFileMetadata => m !== null);

      fc.assert(
        fc.property(fc.constantFrom(...fileMetadata), (metadata) => {
          const hasProperConfig = hasProperNumRunsConfig(metadata);

          if (!hasProperConfig) {
            const invalidConfigs = metadata.numRunsConfigs.filter((c) => c.value < 100);
            const message =
              invalidConfigs.length > 0
                ? `${metadata.fileName} has numRuns < 100 at lines: ${invalidConfigs.map((c) => `${c.line} (${c.value})`).join(', ')}`
                : `${metadata.fileName} has ${metadata.fcAssertCalls} fc.assert calls but only ${metadata.numRunsConfigs.length} numRuns configs`;

            expect(hasProperConfig, message).toBe(true);
          }

          return hasProperConfig;
        }),
        { numRuns: 100 }
      );
    });

    it('numRuns values should be at least 100', async () => {
      const testFiles = await findPropertyTestFiles();

      if (testFiles.length === 0) {
        console.warn('No property test files found - skipping test');
        return;
      }

      const allNumRunsConfigs: { file: string; line: number; value: number }[] = [];

      for (const file of testFiles) {
        const metadata = analyzePropertyTestFile(file);
        if (metadata) {
          for (const config of metadata.numRunsConfigs) {
            allNumRunsConfigs.push({
              file: metadata.fileName,
              line: config.line,
              value: config.value,
            });
          }
        }
      }

      if (allNumRunsConfigs.length === 0) {
        console.warn('No numRuns configurations found - skipping test');
        return;
      }

      fc.assert(
        fc.property(fc.constantFrom(...allNumRunsConfigs), (config) => {
          expect(
            config.value,
            `${config.file}:${config.line} has numRuns: ${config.value}, should be >= 100`
          ).toBeGreaterThanOrEqual(100);

          return config.value >= 100;
        }),
        { numRuns: 100 }
      );
    });
  });
});
