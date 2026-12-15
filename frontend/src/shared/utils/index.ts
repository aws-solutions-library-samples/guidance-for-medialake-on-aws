/**
 * Shared Utilities - Barrel Export
 *
 * Re-exports all shared utility functions.
 */

// Status Helpers
export {
  getStatusColor,
  getStatusIconConfig,
  formatStatusLabel,
  isPositiveStatus,
  isNegativeStatus,
  isLoadingStatus,
} from './statusHelpers';
export type { GenericStatus, ChipColor, StatusIconConfig } from './statusHelpers';

// Locale-aware formatting
export {
  formatCurrency,
  formatDate,
  formatDateTime,
  formatReleaseDate,
  formatTimestampFull,
  formatDuration,
  formatElapsed,
  formatNumber,
  formatRelativeTime,
  formatTime,
} from './format';

// Display formatting for loosely-typed metadata field values
export {
  formatBitrate,
  formatBytes,
  formatFieldNumber,
  formatFieldValue,
  formatSampleRate,
  humanizeFieldLabel,
} from './fieldValue';

// User initials
export { getInitials } from './initials';

// Class composition with Tailwind conflict resolution
export { cn } from './cn';
