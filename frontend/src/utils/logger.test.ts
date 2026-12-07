/**
 * Logger Service Tests
 *
 * Property-based tests using fast-check to verify logger correctness properties.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import {
  Logger,
  LogLevel,
  LogEntry,
  isValidLogLevel,
  serializeLogEntry,
  deserializeLogEntry,
} from './logger';

const LOG_LEVELS: LogLevel[] = ['debug', 'info', 'warn', 'error'];
const LOG_LEVEL_PRIORITY: Record<LogLevel, number> = {
  debug: 0,
  info: 1,
  warn: 2,
  error: 3,
};

// Arbitraries for property-based testing
const logLevelArb = fc.constantFrom<LogLevel>('debug', 'info', 'warn', 'error');
const messageArb = fc.string({ minLength: 1, maxLength: 100 });
const contextArb = fc.option(
  fc.dictionary(fc.string({ minLength: 1, maxLength: 20 }), fc.jsonValue()),
  { nil: undefined }
);

describe('Logger', () => {
  let logger: Logger;

  beforeEach(() => {
    logger = new Logger({ enableConsole: false });
  });

  describe('isValidLogLevel', () => {
    it('should return true for valid log levels', () => {
      LOG_LEVELS.forEach((level) => {
        expect(isValidLogLevel(level)).toBe(true);
      });
    });

    it('should return false for invalid log levels', () => {
      expect(isValidLogLevel('invalid')).toBe(false);
      expect(isValidLogLevel('')).toBe(false);
      expect(isValidLogLevel(undefined)).toBe(false);
    });
  });

  /**
   * Log Level Filtering
   *
   * For any log entry with a level below the configured minimum level,
   * the entry SHALL NOT appear in the log buffer.
   */
  describe('Log Level Filtering', () => {
    it('should filter out logs below minimum level', () => {
      fc.assert(
        fc.property(
          logLevelArb, // minLevel
          logLevelArb, // logLevel
          messageArb,
          (minLevel, logLevel, message) => {
            const testLogger = new Logger({ minLevel, enableConsole: false });

            // Log at the specified level
            testLogger[logLevel](message);

            const buffer = testLogger.getBuffer();
            const minPriority = LOG_LEVEL_PRIORITY[minLevel];
            const logPriority = LOG_LEVEL_PRIORITY[logLevel];

            if (logPriority < minPriority) {
              // Entry should NOT be in buffer
              expect(buffer.length).toBe(0);
            } else {
              // Entry SHOULD be in buffer
              expect(buffer.length).toBe(1);
              expect(buffer[0].level).toBe(logLevel);
              expect(buffer[0].message).toBe(message);
            }
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Log Entry Structure
   *
   * For any log entry created by the Logger, the entry SHALL contain
   * a valid ISO 8601 timestamp, the specified level, and the message.
   */
  describe('Log Entry Structure', () => {
    it('should create entries with valid structure', () => {
      fc.assert(
        fc.property(logLevelArb, messageArb, contextArb, (level, message, context) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

          if (context !== undefined) {
            testLogger[level](message, context as Record<string, unknown>);
          } else {
            testLogger[level](message);
          }

          const buffer = testLogger.getBuffer();
          expect(buffer.length).toBe(1);

          const entry = buffer[0];

          // Verify level
          expect(entry.level).toBe(level);

          // Verify message
          expect(entry.message).toBe(message);

          // Verify timestamp is valid ISO 8601
          expect(entry.timestamp).toBeDefined();
          const parsedDate = new Date(entry.timestamp);
          expect(parsedDate.toISOString()).toBe(entry.timestamp);

          // Verify context if provided
          if (context !== undefined) {
            expect(entry.context).toEqual(context);
          }
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Error Stack Capture
   *
   * For any error-level log entry, the entry SHALL include a non-empty stack trace.
   */
  describe('Error Stack Capture', () => {
    it('should capture stack trace for error level logs', () => {
      fc.assert(
        fc.property(messageArb, contextArb, (message, context) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

          if (context !== undefined) {
            testLogger.error(message, context as Record<string, unknown>);
          } else {
            testLogger.error(message);
          }

          const buffer = testLogger.getBuffer();
          expect(buffer.length).toBe(1);

          const entry = buffer[0];
          expect(entry.stack).toBeDefined();
          expect(typeof entry.stack).toBe('string');
          expect(entry.stack!.length).toBeGreaterThan(0);
        }),
        { numRuns: 100 }
      );
    });

    it('should NOT capture stack trace for non-error level logs', () => {
      const nonErrorLevels: LogLevel[] = ['debug', 'info', 'warn'];

      fc.assert(
        fc.property(fc.constantFrom<LogLevel>(...nonErrorLevels), messageArb, (level, message) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });
          testLogger[level](message);

          const buffer = testLogger.getBuffer();
          expect(buffer.length).toBe(1);
          expect(buffer[0].stack).toBeUndefined();
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Buffer FIFO Behavior
   *
   * For any sequence of N log entries where N exceeds buffer size B,
   * the buffer SHALL contain exactly B entries, and those entries
   * SHALL be the most recent B entries in order.
   */
  describe('Buffer FIFO Behavior', () => {
    it('should maintain FIFO order and size limit', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 1, max: 20 }), // bufferSize
          fc.integer({ min: 1, max: 50 }), // numEntries
          fc.array(messageArb, { minLength: 1, maxLength: 50 }),
          (bufferSize, numEntries, messages) => {
            const testLogger = new Logger({
              minLevel: 'debug',
              enableConsole: false,
              bufferSize,
            });

            // Log entries
            const actualMessages = messages.slice(0, numEntries);
            actualMessages.forEach((msg) => testLogger.debug(msg));

            const buffer = testLogger.getBuffer();

            // Buffer should not exceed configured size
            expect(buffer.length).toBeLessThanOrEqual(bufferSize);

            // Buffer should contain the most recent entries
            const expectedCount = Math.min(actualMessages.length, bufferSize);
            expect(buffer.length).toBe(expectedCount);

            // Verify entries are the most recent ones in order
            const expectedMessages = actualMessages.slice(-bufferSize);
            buffer.forEach((entry, index) => {
              expect(entry.message).toBe(expectedMessages[index]);
            });
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Buffer Immutability
   *
   * For any call to getBuffer(), modifying the returned array
   * SHALL NOT affect the internal buffer state.
   */
  describe('Buffer Immutability', () => {
    it('should return immutable copy of buffer', () => {
      fc.assert(
        fc.property(fc.array(messageArb, { minLength: 1, maxLength: 10 }), (messages) => {
          const testLogger = new Logger({ minLevel: 'debug', enableConsole: false });

          // Add entries
          messages.forEach((msg) => testLogger.debug(msg));

          // Get buffer and modify it
          const buffer1 = testLogger.getBuffer();
          const originalLength = buffer1.length;

          // Mutate the returned array
          buffer1.push({
            level: 'debug',
            message: 'mutated',
            timestamp: new Date().toISOString(),
          });
          buffer1.pop();
          buffer1.shift();

          // Get buffer again - should be unchanged
          const buffer2 = testLogger.getBuffer();
          expect(buffer2.length).toBe(originalLength);

          // Verify original entries are intact
          messages.forEach((msg, index) => {
            expect(buffer2[index].message).toBe(msg);
          });
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Log Entry Serialization Round-Trip
   *
   * For any valid LogEntry object, serializing to JSON and deserializing
   * SHALL produce an equivalent object.
   */
  describe('Log Entry Serialization Round-Trip', () => {
    // Custom arbitrary that avoids -0 (which becomes 0 after JSON round-trip)
    const jsonSafeValue = fc.oneof(
      fc.string(),
      fc.integer(),
      fc.boolean(),
      fc.constant(null),
      fc.array(fc.string(), { maxLength: 3 })
    );
    const jsonSafeContextArb = fc.option(
      fc.dictionary(fc.string({ minLength: 1, maxLength: 20 }), jsonSafeValue),
      { nil: undefined }
    );

    it('should serialize and deserialize log entries correctly', () => {
      fc.assert(
        fc.property(
          logLevelArb,
          messageArb,
          jsonSafeContextArb,
          fc.option(fc.string(), { nil: undefined }),
          (level, message, context, stack) => {
            const entry: LogEntry = {
              level,
              message,
              timestamp: new Date().toISOString(),
            };

            if (context !== undefined) {
              entry.context = context as Record<string, unknown>;
            }
            if (stack !== undefined) {
              entry.stack = stack;
            }

            // Serialize
            const json = serializeLogEntry(entry);

            // Verify valid JSON
            expect(() => JSON.parse(json)).not.toThrow();

            // Deserialize
            const restored = deserializeLogEntry(json);

            // Verify equivalence
            expect(restored.level).toBe(entry.level);
            expect(restored.message).toBe(entry.message);
            expect(restored.timestamp).toBe(entry.timestamp);
            expect(restored.context).toEqual(entry.context);
            expect(restored.stack).toBe(entry.stack);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  describe('Unit Tests', () => {
    it('should clear buffer', () => {
      logger.debug('test');
      expect(logger.getBuffer().length).toBe(1);

      logger.clearBuffer();
      expect(logger.getBuffer().length).toBe(0);
    });

    it('should get and set config', () => {
      const config = logger.getConfig();
      expect(config.minLevel).toBeDefined();

      logger.setConfig({ minLevel: 'error' });
      expect(logger.getConfig().minLevel).toBe('error');
    });
  });
});
