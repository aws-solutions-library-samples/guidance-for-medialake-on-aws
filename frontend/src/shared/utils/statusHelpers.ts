/**
 * Status Helpers - Utility functions for status-related styling and display
 *
 * Provides consistent status color mapping and icons across the application.
 * Used by ConnectorCard, AssetCard, and other components that display status.
 */

/**
 * Generic status type that covers common status values across features
 */
export type GenericStatus =
  | 'active'
  | 'inactive'
  | 'error'
  | 'syncing'
  | 'pending'
  | 'processing'
  | 'completed'
  | 'failed'
  | 'warning'
  | 'success'
  | 'draft'
  | 'published';

/**
 * Chip color type
 */
export type ChipColor = 'success' | 'default' | 'danger' | 'primary' | 'warning' | 'secondary';

/**
 * Maps a generic status to a chip color
 *
 * @param status - The status value to map
 * @returns The corresponding chip color
 *
 * @example
 * ```tsx
 * <Chip color={getStatusColor('active')}>Active</Chip>
 * ```
 */
export function getStatusColor(status: string): ChipColor {
  const normalizedStatus = status.toLowerCase();

  switch (normalizedStatus) {
    // Success states
    case 'active':
    case 'completed':
    case 'success':
    case 'published':
      return 'success';

    // Danger states
    case 'error':
    case 'failed':
      return 'danger';

    // Warning states
    case 'warning':
      return 'warning';

    // Primary/active states
    case 'syncing':
    case 'processing':
    case 'pending':
      return 'primary';

    // Default/inactive states
    case 'inactive':
    case 'draft':
    default:
      return 'default';
  }
}

/**
 * Status icon configuration
 */
export interface StatusIconConfig {
  /** Icon name from iconify or heroicons */
  iconName: string;
  /** Optional CSS class for styling */
  className?: string;
}

/**
 * Maps a status to an icon configuration
 *
 * @param status - The status value to map
 * @returns Icon configuration object
 *
 * @example
 * ```tsx
 * const iconConfig = getStatusIconConfig('active');
 * <Icon icon={iconConfig.iconName} className={iconConfig.className} />
 * ```
 */
export function getStatusIconConfig(status: string): StatusIconConfig {
  const normalizedStatus = status.toLowerCase();

  switch (normalizedStatus) {
    case 'active':
    case 'completed':
    case 'success':
    case 'published':
      return { iconName: 'heroicons:check-circle', className: 'text-success' };

    case 'error':
    case 'failed':
      return { iconName: 'heroicons:x-circle', className: 'text-danger' };

    case 'warning':
      return { iconName: 'heroicons:exclamation-triangle', className: 'text-warning' };

    case 'syncing':
    case 'processing':
      return { iconName: 'heroicons:arrow-path', className: 'text-primary animate-spin' };

    case 'pending':
      return { iconName: 'heroicons:clock', className: 'text-primary' };

    case 'inactive':
    case 'draft':
    default:
      return { iconName: 'heroicons:minus-circle', className: 'text-default' };
  }
}

/**
 * Formats a status string for display (capitalizes first letter)
 *
 * @param status - The status value to format
 * @returns Formatted status string
 *
 * @example
 * ```tsx
 * formatStatusLabel('active') // "Active"
 * formatStatusLabel('in_progress') // "In progress"
 * ```
 */
export function formatStatusLabel(status: string): string {
  // Replace underscores with spaces and capitalize first letter
  const formatted = status.replace(/_/g, ' ').toLowerCase();
  return formatted.charAt(0).toUpperCase() + formatted.slice(1);
}

/**
 * Determines if a status represents an "active" or "success" state
 *
 * @param status - The status value to check
 * @returns Whether the status is positive
 */
export function isPositiveStatus(status: string): boolean {
  const positiveStatuses = ['active', 'completed', 'success', 'published'];
  return positiveStatuses.includes(status.toLowerCase());
}

/**
 * Determines if a status represents an "error" or "failed" state
 *
 * @param status - The status value to check
 * @returns Whether the status is negative
 */
export function isNegativeStatus(status: string): boolean {
  const negativeStatuses = ['error', 'failed'];
  return negativeStatuses.includes(status.toLowerCase());
}

/**
 * Determines if a status represents a "loading" or "processing" state
 *
 * @param status - The status value to check
 * @returns Whether the status is a loading state
 */
export function isLoadingStatus(status: string): boolean {
  const loadingStatuses = ['syncing', 'processing', 'pending'];
  return loadingStatuses.includes(status.toLowerCase());
}
