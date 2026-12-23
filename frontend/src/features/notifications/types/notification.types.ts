/**
 * Notification Types
 *
 * TypeScript type definitions for the notification system.
 */

/**
 * All supported notification types in the system.
 * Extensible for future notification types.
 */
export type NotificationType =
  | 'job_started'
  | 'job_progress'
  | 'job_completed'
  | 'job_failed'
  | 'comment_added'
  | 'comment_mention'
  | 'approval_requested'
  | 'approval_granted'
  | 'approval_rejected'
  | 'asset_shared'
  | 'system_announcement'
  /** An entity view this user published is no longer what readers see. */
  | 'entity_view_superseded'
  /** Archived files of the user's download are being restored (persisted; hours). */
  | 'download_restore_started'
  /** The user (or their team) was granted access to a collection. */
  | 'collection_granted'
  /** An integration's sign-in was lost; its connectors need an administrator to reconnect. */
  | 'integration_authorization_lost'
  /** A message a pipeline step sent to the user or their team. */
  | 'pipeline_message';

/**
 * Notification priority levels.
 * - low: Never shows toast, notification center only
 * - normal: Default routing based on type
 * - high: Always shows toast regardless of type
 */
export type NotificationPriority = 'low' | 'normal' | 'high';

/** Visual/priority severity — drives the center's tab filters + colors. */
export type NotificationSeverity = 'critical' | 'warning' | 'success' | 'info';

/** Kind of inline action a notification can carry. */
export type NotificationActionKind = 'navigate' | 'dismiss';

/** A single inline action button on a notification. */
export interface NotificationAction {
  id: string;
  label: string;
  kind: NotificationActionKind;
  /** Target for navigate actions. */
  url?: string;
}

/**
 * Core notification entity stored in DynamoDB and displayed in UI.
 */
export interface Notification {
  /** Unique notification identifier */
  notificationId: string;
  /** Tenant identifier */
  tenantId?: string;
  /** Type of notification for routing and display */
  type: NotificationType;
  /** Notification title (displayed prominently) */
  title: string;
  /** Notification body/description */
  body: string;
  /** Whether the notification has been read */
  read: boolean;
  /** Priority level affecting routing behavior */
  priority: NotificationPriority;
  /** Severity for filtering + coloring (derived server-side when unset). */
  severity?: NotificationSeverity;
  /** Inline action buttons (Retry / View / View Details). */
  actions?: NotificationAction[];
  /** Optional URL to navigate to when clicked */
  actionUrl?: string;
  /** Optional metadata for custom handling */
  metadata?: Record<string, unknown>;
  /** Optional key for grouping related notifications */
  groupKey?: string;
  /** ISO timestamp of when notification was created */
  createdAt: string;
  /** Server field alias for the creation time (mapped to createdAt on read). */
  timestamp?: string;
  /** ISO timestamp of when notification was last updated */
  updatedAt?: string;
}

/**
 * Filters for querying notifications.
 */
export interface NotificationFilters {
  /** Filter by read status */
  read?: boolean;
  /** Filter by notification type */
  type?: NotificationType;
  /** Maximum number of results to return */
  pageSize?: number;
  /** Pagination cursor for next page */
  cursor?: string;
}

/**
 * User notification preferences.
 */
export interface NotificationPreferences {
  /** Notification types the user has disabled */
  disabledTypes: NotificationType[];
  /** Whether real-time WebSocket delivery is enabled */
  realtimeEnabled: boolean;
  /** Master switch for ephemeral toast popups */
  toastEnabled: boolean;
  /** Types for which toast is suppressed even when the master switch is on */
  toastDisabledTypes: NotificationType[];
  /** Whether email notifications are enabled (future) */
  emailEnabled: boolean;
  /** Whether push notifications are enabled (future) */
  pushEnabled: boolean;
}

/**
 * Unread count response.
 */
export interface UnreadCountResponse {
  /** Number of unread notifications */
  count: number;
}

/**
 * WebSocket message types.
 *
 * - `notification`: Standard notification payload
 * - `heartbeat`: Connection keep-alive
 * - `subscribe`: Subscription management
 * - `ThemeUpdated`: Admin theme CRUD broadcast (consumed by theme-management feature)
 */
export type WebSocketMessageType = 'notification' | 'heartbeat' | 'subscribe' | 'ThemeUpdated';

/**
 * WebSocket message structure.
 */
export interface WebSocketMessage {
  /** Message type */
  type: WebSocketMessageType;
  /** Message payload (varies by type) */
  payload?: Notification | Record<string, unknown>;
}

/**
 * WebSocket connection states.
 */
export type ConnectionState =
  'disconnected' | 'connecting' | 'connected' | 'reconnecting' | 'error';

/**
 * Notification-center summary counts (feeds the severity tab filters).
 */
export interface NotificationSummary {
  total: number;
  unread: number;
  bySeverity: Record<NotificationSeverity, number>;
  bySeverityUnread: Record<NotificationSeverity, number>;
}
