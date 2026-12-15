/**
 * Shared views for structured data: log lines and JSON values.
 *
 * `CodeEditor` (Monaco, in `../editor`) stays the home of whole documents. These
 * are the lightweight views for values read in passing, and the pure helpers
 * every one of them needs, so a payload is masked, formatted, copied and
 * downloaded the same way wherever it appears.
 */

export { JsonView, type JsonViewProps } from './JsonView';
export { LogViewer, type LogViewerProps, type LogViewerLine } from './LogViewer';
export {
  CopyTextButton,
  DownloadTextButton,
  type CopyTextButtonProps,
  type DownloadTextButtonProps,
} from './textActions';
export { downloadText } from './downloadText';
export { maskSecrets, isSecretKey, MASKED_VALUE } from './maskSecrets';
export { formatStructured, formatBytes } from './formatStructured';
export {
  parseLogLine,
  normalizeLogLevel,
  countLogLevels,
  formatLogTime,
  formatLogInstant,
  LOG_LEVELS,
  IDENTITY_FIELDS,
  type ParsedLogLine,
  type LogLevel,
  type LogLineKind,
  type LogTimeZone,
} from './logLine';
