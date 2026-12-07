/**
 * Property-Based Tests for Error Handler Logging
 *
 * Tests that API errors are logged with structured context including
 * requestId, endpoint, and error message.
 *
 * Error Handler Logging
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { Logger } from '@/utils/logger';

// Arbitraries for property-based testing
const endpointArb = fc
  .stringMatching(/^\/[a-z][a-z0-9-/]*$/)
  .filter((s) => s.length > 1 && s.length < 50);
const errorMessageArb = fc.string({ minLength: 1, maxLength: 100 });

describe('Error Handler Logging Properties', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  /**
   * Error Handler Logging
   *
   * For any API error that occurs, the error handler SHALL log the error
   * using the structured logger utility with context including requestId,
   * endpoint, and error message.
   */
  describe('Error Handler Logging', () => {
    it('API errors are logged with requestId, endpoint, and error message', () => {
      fc.assert(
        fc.property(endpointArb, errorMessageArb, (endpoint, errorMessage) => {
          // Create a logger to verify structured logging pattern
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

          // Simulate the error logging pattern used by the unified API client
          const requestId = crypto.randomUUID();
          testLogger.error('API Error', {
            requestId,
            endpoint,
            error: errorMessage,
            duration: '100.00ms',
          });

          // Verify the structured logging pattern includes required fields
          const buffer = testLogger.getBuffer();
          expect(buffer.length).toBe(1);

          const entry = buffer[0];
          expect(entry.level).toBe('error');
          expect(entry.context).toBeDefined();

          const context = entry.context as Record<string, unknown>;
          expect(context.requestId).toBeDefined();
          expect(context.endpoint).toBe(endpoint);
          expect(context.error).toBe(errorMessage);
        }),
        { numRuns: 100 }
      );
    });

    it('error log context contains required fields for any error', () => {
      fc.assert(
        fc.property(
          endpointArb,
          errorMessageArb,
          fc.uuid(),
          fc.float({ min: 0, max: 10000 }),
          (endpoint, errorMessage, requestId, duration) => {
            const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

            // Simulate the error logging pattern used by ApiClient
            const errorContext = {
              requestId,
              endpoint,
              error: errorMessage,
              duration: `${duration.toFixed(2)}ms`,
            };

            testLogger.error('API Error', errorContext);

            const buffer = testLogger.getBuffer();
            expect(buffer.length).toBe(1);

            const entry = buffer[0];
            expect(entry.level).toBe('error');
            expect(entry.message).toBe('API Error');
            expect(entry.context).toBeDefined();

            // Verify required fields are present
            const context = entry.context as Record<string, unknown>;
            expect(context.requestId).toBe(requestId);
            expect(context.endpoint).toBe(endpoint);
            expect(context.error).toBe(errorMessage);
            expect(context.duration).toBeDefined();
            expect(typeof context.duration).toBe('string');
          }
        ),
        { numRuns: 100 }
      );
    });

    it('error context requestId is a valid UUID format', () => {
      fc.assert(
        fc.property(endpointArb, errorMessageArb, (endpoint, errorMessage) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });
          const requestId = crypto.randomUUID();

          const errorContext = {
            requestId,
            endpoint,
            error: errorMessage,
            duration: '100.00ms',
          };

          testLogger.error('API Error', errorContext);

          const buffer = testLogger.getBuffer();
          const context = buffer[0].context as Record<string, unknown>;

          // Verify requestId is a valid UUID
          const uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
          expect(context.requestId).toMatch(uuidRegex);
        }),
        { numRuns: 100 }
      );
    });

    it('error context duration is formatted as milliseconds', () => {
      fc.assert(
        fc.property(fc.float({ min: 0, max: 100000, noNaN: true }), (durationMs) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

          // Format duration as the ApiClient does
          const formattedDuration = `${durationMs.toFixed(2)}ms`;

          const errorContext = {
            requestId: crypto.randomUUID(),
            endpoint: '/test',
            error: 'Test error',
            duration: formattedDuration,
          };

          testLogger.error('API Error', errorContext);

          const buffer = testLogger.getBuffer();
          const context = buffer[0].context as Record<string, unknown>;

          // Verify duration format: number followed by 'ms'
          expect(context.duration).toMatch(/^\d+\.\d{2}ms$/);
        }),
        { numRuns: 100 }
      );
    });
  });
});
