/**
 * Debug Panel Component
 *
 * Development-only overlay for viewing logs and performance metrics.
 */

import { useState, useEffect, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { clsx } from 'clsx';
import { logger, LogEntry, LogLevel } from '@/utils/logger';
import { usePerformanceMonitor } from '@/utils/performanceMonitor';
import { useI18n } from '@/i18n';
import { formatTime as sharedFormatTime } from '@/shared/utils/format';

interface DebugPanelProps {
  defaultExpanded?: boolean;
}

const LOG_LEVEL_COLORS: Record<LogLevel, string> = {
  debug: 'text-text-secondary',
  info: 'text-primary',
  warn: 'text-status-warning-text',
  error: 'text-status-error-text',
};

/**
 * Check if running in development mode
 */
function isDevelopment(): boolean {
  return typeof window !== 'undefined' && window.location.hostname === 'localhost';
}

/**
 * Format bytes to human readable string
 */
function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${(bytes / Math.pow(k, i)).toFixed(1)} ${sizes[i]}`;
}

/**
 * Format timestamp for display
 */
function formatTime(timestamp: string): string {
  // Delegate to the canonical locale-aware formatter (single source of truth).
  return sharedFormatTime(timestamp, {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function DebugPanel({ defaultExpanded = false }: DebugPanelProps) {
  const { t } = useI18n(['common']);
  const [isExpanded, setIsExpanded] = useState(defaultExpanded);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [filter, setFilter] = useState<LogLevel | 'all'>('all');
  const { getMemoryUsage } = usePerformanceMonitor();

  // Refresh logs periodically
  useEffect(() => {
    const updateLogs = () => {
      setLogs(logger.getBuffer());
    };

    updateLogs();
    const interval = setInterval(updateLogs, 1000);

    return () => clearInterval(interval);
  }, []);

  const handleToggle = useCallback(() => {
    setIsExpanded((prev) => !prev);
  }, []);

  const handleClear = useCallback(() => {
    logger.clearBuffer();
    setLogs([]);
  }, []);

  // Return null in production - check after hooks to maintain consistent hook order
  if (!isDevelopment()) {
    return null;
  }

  const filteredLogs = filter === 'all' ? logs : logs.filter((log) => log.level === filter);

  const memory = getMemoryUsage();

  return (
    <div className="fixed bottom-4 right-4 z-50">
      {/* Toggle Button */}
      <button
        onClick={handleToggle}
        className={clsx(
          'px-3 py-2 rounded-lg text-xs font-mono transition-all duration-200',
          'surface-backdrop border shadow-lg',
          'bg-[var(--surface-bg)] border-[var(--surface-border)] text-[var(--color-text)]',
          'hover:bg-[var(--surface-bg-hover)]',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
        aria-label={isExpanded ? 'Collapse debug panel' : 'Expand debug panel'}
        aria-expanded={isExpanded}
      >
        🐛 {t('DEBUG.TITLE')} {logs.length > 0 && `(${logs.length})`}
      </button>

      {/* Panel */}
      <AnimatePresence>
        {isExpanded && (
          <motion.div
            initial={{ opacity: 0, y: 10, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 10, scale: 0.95 }}
            transition={{ duration: 0.2 }}
            className={clsx(
              'absolute bottom-12 right-0 w-96 max-h-96 rounded-xl overflow-hidden',
              'surface-backdrop surface-noise border shadow-xl',
              'bg-[var(--surface-bg)] border-[var(--surface-border)]'
            )}
          >
            {/* Header */}
            <div className="flex items-center justify-between px-4 py-2 border-b border-border">
              <span className="text-sm font-semibold text-text">{t('DEBUG.PANEL_TITLE')}</span>
              <div className="flex items-center gap-2">
                <select
                  value={filter}
                  onChange={(e) => setFilter(e.target.value as LogLevel | 'all')}
                  className={clsx(
                    'text-xs px-2 py-1 rounded border',
                    // Input-well tokens — surface-bg inside the glass panel
                    // stacked a second translucent layer.
                    'bg-[var(--input-bg)] border-[var(--input-border)] text-[var(--color-text)]'
                  )}
                  aria-label={t('DEBUG.FILTER_LEVEL')}
                >
                  <option value="all">{t('LABELS.ALL')}</option>
                  <option value="debug">{t('DEBUG.LEVEL_DEBUG')}</option>
                  <option value="info">{t('DEBUG.LEVEL_INFO')}</option>
                  <option value="warn">{t('DEBUG.LEVEL_WARN')}</option>
                  <option value="error">{t('DEBUG.LEVEL_ERROR')}</option>
                </select>
                <button
                  onClick={handleClear}
                  className="text-xs px-2 py-1 rounded text-text-secondary hover:text-text"
                  aria-label={t('DEBUG.CLEAR_LOGS')}
                >
                  {t('ACTIONS.CLEAR')}
                </button>
              </div>
            </div>

            {/* Memory Stats */}
            {memory && (
              <div className="px-4 py-2 text-xs font-mono border-b border-border text-text-secondary">
                {t('DEBUG.MEMORY')}: {formatBytes(memory.used)} / {formatBytes(memory.total)}
              </div>
            )}

            {/* Log Entries */}
            <div className="overflow-y-auto max-h-64 p-2">
              {filteredLogs.length === 0 ? (
                <div className="text-center py-8 text-sm text-text-secondary">
                  {t('DEBUG.NO_LOGS')}
                </div>
              ) : (
                <div className="space-y-1">
                  {filteredLogs
                    .slice(-50)
                    .reverse()
                    .map((log, index) => (
                      <div
                        key={`${log.timestamp}-${index}`}
                        className={clsx('text-xs font-mono p-2 rounded', 'bg-[var(--surface-bg)]')}
                      >
                        <div className="flex items-start gap-2">
                          <span
                            className={clsx(
                              'uppercase font-bold w-12',
                              LOG_LEVEL_COLORS[log.level]
                            )}
                          >
                            {log.level}
                          </span>
                          <span className="text-text-secondary">{formatTime(log.timestamp)}</span>
                        </div>
                        <div className="mt-1 break-words text-text">{log.message}</div>
                        {log.context && (
                          <div className="mt-1 text-[10px] break-all text-text-secondary">
                            {JSON.stringify(log.context).slice(0, 200)}
                          </div>
                        )}
                      </div>
                    ))}
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

export default DebugPanel;
