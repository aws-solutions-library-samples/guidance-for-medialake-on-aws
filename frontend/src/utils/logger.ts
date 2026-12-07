/**
 * Centralized Logger Service
 *
 * Provides structured logging with configurable levels, buffering, and remote reporting.
 */

export type LogLevel = 'debug' | 'info' | 'warn' | 'error';

export interface LogEntry {
  level: LogLevel;
  message: string;
  timestamp: string;
  context?: Record<string, unknown>;
  stack?: string;
}

export interface LoggerConfig {
  minLevel: LogLevel;
  enableConsole: boolean;
  enableRemote: boolean;
  remoteEndpoint?: string;
  bufferSize: number;
}

const LOG_LEVEL_PRIORITY: Record<LogLevel, number> = {
  debug: 0,
  info: 1,
  warn: 2,
  error: 3,
};

const DEFAULT_BUFFER_SIZE = 100;

/**
 * Validates if a string is a valid LogLevel
 */
export function isValidLogLevel(level: string | undefined): level is LogLevel {
  return level !== undefined && level in LOG_LEVEL_PRIORITY;
}

export class Logger {
  private config: LoggerConfig;
  private buffer: LogEntry[] = [];

  constructor(config: Partial<LoggerConfig> = {}) {
    this.config = {
      minLevel: config.minLevel ?? 'debug',
      enableConsole: config.enableConsole ?? true,
      enableRemote: config.enableRemote ?? false,
      remoteEndpoint: config.remoteEndpoint,
      bufferSize: config.bufferSize ?? DEFAULT_BUFFER_SIZE,
    };
  }

  /**
   * Check if a log level should be processed based on minimum level
   */
  private shouldLog(level: LogLevel): boolean {
    return LOG_LEVEL_PRIORITY[level] >= LOG_LEVEL_PRIORITY[this.config.minLevel];
  }

  /**
   * Format a log entry with timestamp and optional stack trace
   */
  private formatEntry(
    level: LogLevel,
    message: string,
    context?: Record<string, unknown>
  ): LogEntry {
    const entry: LogEntry = {
      level,
      message,
      timestamp: new Date().toISOString(),
    };

    if (context !== undefined) {
      entry.context = context;
    }

    if (level === 'error') {
      entry.stack = new Error().stack;
    }

    return entry;
  }

  /**
   * Add entry to buffer, removing oldest if buffer is full (FIFO)
   */
  private addToBuffer(entry: LogEntry): void {
    this.buffer.push(entry);
    if (this.buffer.length > this.config.bufferSize) {
      this.buffer.shift();
    }
  }

  /**
   * Output entry to console
   */
  private outputToConsole(entry: LogEntry): void {
    const prefix = `[${entry.timestamp}] [${entry.level.toUpperCase()}]`;
    const args: unknown[] = [prefix, entry.message];
    if (entry.context) {
      args.push(entry.context);
    }
    console[entry.level](...args);
  }

  /**
   * Send error entries to remote endpoint
   */
  private async sendToRemote(entry: LogEntry): Promise<void> {
    if (!this.config.remoteEndpoint) return;

    try {
      await fetch(this.config.remoteEndpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(entry),
      });
    } catch {
      // Silently fail - don't throw from logging
    }
  }

  /**
   * Core logging method
   */
  private log(level: LogLevel, message: string, context?: Record<string, unknown>): void {
    if (!this.shouldLog(level)) return;

    const entry = this.formatEntry(level, message, context);
    this.addToBuffer(entry);

    // Always output errors and warnings to console, even in production.
    // Other levels respect the enableConsole config.
    if (this.config.enableConsole || level === 'error' || level === 'warn') {
      this.outputToConsole(entry);
    }

    if (this.config.enableRemote && level === 'error') {
      this.sendToRemote(entry);
    }
  }

  debug(message: string, context?: Record<string, unknown>): void {
    this.log('debug', message, context);
  }

  info(message: string, context?: Record<string, unknown>): void {
    this.log('info', message, context);
  }

  warn(message: string, context?: Record<string, unknown>): void {
    this.log('warn', message, context);
  }

  error(message: string, context?: Record<string, unknown>): void {
    this.log('error', message, context);
  }

  /**
   * Get a copy of the log buffer (immutable)
   */
  getBuffer(): LogEntry[] {
    return [...this.buffer];
  }

  /**
   * Clear the log buffer
   */
  clearBuffer(): void {
    this.buffer = [];
  }

  /**
   * Get current configuration
   */
  getConfig(): Readonly<LoggerConfig> {
    return { ...this.config };
  }

  /**
   * Update configuration
   */
  setConfig(config: Partial<LoggerConfig>): void {
    this.config = { ...this.config, ...config };
  }
}

/**
 * Serialize a LogEntry to JSON string
 */
export function serializeLogEntry(entry: LogEntry): string {
  return JSON.stringify(entry);
}

/**
 * Deserialize a JSON string to LogEntry
 */
export function deserializeLogEntry(json: string): LogEntry {
  return JSON.parse(json) as LogEntry;
}

/**
 * Create a logger with environment-aware defaults
 * Call this function to get a logger configured for the current environment
 */
export function createLogger(overrides: Partial<LoggerConfig> = {}): Logger {
  // These will be replaced by Vite at build time
  const isDev = typeof window !== 'undefined' && window.location.hostname === 'localhost';

  return new Logger({
    minLevel: isDev ? 'debug' : 'warn',
    enableConsole: isDev,
    enableRemote: !isDev,
    ...overrides,
  });
}

/**
 * Detect if running in development mode
 * Uses Vite's import.meta.env which is replaced at build time
 */
const isDevelopment = (): boolean => {
  try {
    // Vite replaces import.meta.env.DEV at build time
    return import.meta.env.DEV === true;
  } catch {
    // Fallback for non-Vite environments
    return typeof window !== 'undefined' && window.location.hostname === 'localhost';
  }
};

/**
 * Global logger instance - automatically configured based on environment
 * - Development: debug level, console enabled, remote disabled
 * - Production: warn level, console disabled, remote enabled
 *
 * SECURITY: In production, only warn and error levels are logged to prevent
 * accidental exposure of sensitive information through debug logs.
 */
export const logger = new Logger({
  minLevel: isDevelopment() ? 'debug' : 'warn',
  enableConsole: isDevelopment(),
  enableRemote: !isDevelopment(),
  bufferSize: DEFAULT_BUFFER_SIZE,
});
