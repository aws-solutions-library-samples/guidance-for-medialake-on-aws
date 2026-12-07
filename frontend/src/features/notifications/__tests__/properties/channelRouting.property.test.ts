/**
 * Channel Routing Property Tests
 *
 * Property-based tests for notification channel routing.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  routeNotification,
  shouldPersist,
  ROUTING_TABLE,
  type Channel,
} from '../../utils/channelRouter';
import type { Notification, NotificationType, NotificationPriority } from '../../types';

// Arbitrary generators for notification types and priorities
const notificationTypeArb = fc.constantFrom<NotificationType>(
  'job_started',
  'job_progress',
  'job_completed',
  'job_failed',
  'comment_added',
  'comment_mention',
  'approval_requested',
  'approval_granted',
  'approval_rejected',
  'asset_shared',
  'system_announcement'
);

const priorityArb = fc.constantFrom<NotificationPriority>('low', 'normal', 'high');

// Generator for a complete notification
const notificationArb = fc.record({
  notificationId: fc.uuid(),
  type: notificationTypeArb,
  title: fc.string({ minLength: 1, maxLength: 100 }),
  body: fc.string({ minLength: 0, maxLength: 500 }),
  read: fc.boolean(),
  priority: priorityArb,
  actionUrl: fc.option(fc.webUrl(), { nil: undefined }),
  groupKey: fc.option(fc.string(), { nil: undefined }),
  createdAt: fc
    .date({ min: new Date('2020-01-01'), max: new Date('2030-12-31') })
    .filter((d) => !isNaN(d.getTime()))
    .map((d) => d.toISOString()),
}) as fc.Arbitrary<Notification>;

describe('Channel Routing Properties', () => {
  /**
   * Channel Routing by Type
   *
   * For any notification type with normal priority, the channel routing function
   * SHALL return channels consistent with the routing table.
   */
  it('routes normal priority notifications according to routing table', () => {
    fc.assert(
      fc.property(notificationTypeArb, (type) => {
        const notification: Notification = {
          notificationId: 'test-id',
          type,
          title: 'Test',
          body: 'Test body',
          read: false,
          priority: 'normal',
          createdAt: new Date().toISOString(),
        };

        const channels = routeNotification(notification);
        const config = ROUTING_TABLE[type];

        // Check toast routing
        if (config.toast) {
          expect(channels).toContain('toast');
        } else {
          expect(channels).not.toContain('toast');
        }

        // Check notification center routing
        if (config.notificationCenter) {
          expect(channels).toContain('notification_center');
        } else {
          expect(channels).not.toContain('notification_center');
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Priority Override - High
   *
   * For any notification with priority "high", the routing function
   * SHALL include "toast" in the returned channels regardless of type defaults.
   */
  it('high priority notifications always include toast channel', () => {
    fc.assert(
      fc.property(notificationTypeArb, (type) => {
        const notification: Notification = {
          notificationId: 'test-id',
          type,
          title: 'Test',
          body: 'Test body',
          read: false,
          priority: 'high',
          createdAt: new Date().toISOString(),
        };

        const channels = routeNotification(notification);
        expect(channels).toContain('toast');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Priority Override - Low
   *
   * For any notification with priority "low", the routing function
   * SHALL NOT include "toast" in the returned channels regardless of type defaults.
   */
  it('low priority notifications never include toast channel', () => {
    fc.assert(
      fc.property(notificationTypeArb, (type) => {
        const notification: Notification = {
          notificationId: 'test-id',
          type,
          title: 'Test',
          body: 'Test body',
          read: false,
          priority: 'low',
          createdAt: new Date().toISOString(),
        };

        const channels = routeNotification(notification);
        expect(channels).not.toContain('toast');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Notification Persistence Determination
   *
   * For any notification type, the persistence decision SHALL be true for all types
   * except "job_started" and "job_progress".
   */
  it('persistence is false only for job_started and job_progress', () => {
    fc.assert(
      fc.property(notificationTypeArb, (type) => {
        const persist = shouldPersist(type);

        if (type === 'job_started' || type === 'job_progress') {
          expect(persist).toBe(false);
        } else {
          expect(persist).toBe(true);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Routing is deterministic
   *
   * For any notification, calling routeNotification multiple times
   * SHALL return the same channels.
   */
  it('routing is deterministic for the same notification', () => {
    fc.assert(
      fc.property(notificationArb, (notification) => {
        const channels1 = routeNotification(notification);
        const channels2 = routeNotification(notification);
        const channels3 = routeNotification(notification);

        expect(channels1).toEqual(channels2);
        expect(channels2).toEqual(channels3);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Routing table completeness
   *
   * For any notification type, the routing table SHALL have a configuration entry.
   */
  it('routing table has configuration for all notification types', () => {
    const allTypes: NotificationType[] = [
      'job_started',
      'job_progress',
      'job_completed',
      'job_failed',
      'comment_added',
      'comment_mention',
      'approval_requested',
      'approval_granted',
      'approval_rejected',
      'asset_shared',
      'system_announcement',
    ];

    fc.assert(
      fc.property(fc.constantFrom(...allTypes), (type) => {
        expect(ROUTING_TABLE[type]).toBeDefined();
        expect(typeof ROUTING_TABLE[type].toast).toBe('boolean');
        expect(typeof ROUTING_TABLE[type].notificationCenter).toBe('boolean');
        expect(typeof ROUTING_TABLE[type].persist).toBe('boolean');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Channels are valid
   *
   * For any notification, the returned channels SHALL only contain valid channel types.
   */
  it('returned channels are always valid channel types', () => {
    const validChannels: Channel[] = ['toast', 'notification_center', 'realtime_indicator'];

    fc.assert(
      fc.property(notificationArb, (notification) => {
        const channels = routeNotification(notification);

        channels.forEach((channel) => {
          expect(validChannels).toContain(channel);
        });
      }),
      { numRuns: 100 }
    );
  });
});

describe('Toast preference gating', () => {
  const toastingNotification = (priority: NotificationPriority = 'normal'): Notification =>
    ({
      notificationId: 'n-1',
      userId: 'u-1',
      type: 'comment_mention', // toast=true at normal
      title: 'x',
      body: 'y',
      read: false,
      priority,
      createdAt: new Date().toISOString(),
    }) as unknown as Notification;

  it('shows toast when preferences enable it', () => {
    const channels = routeNotification(toastingNotification(), { toastEnabled: true });
    expect(channels).toContain('toast');
  });

  it('suppresses toast when the master switch is off', () => {
    const channels = routeNotification(toastingNotification(), { toastEnabled: false });
    expect(channels).not.toContain('toast');
    expect(channels).toContain('notification_center');
  });

  it('suppresses toast for a muted type', () => {
    const channels = routeNotification(toastingNotification(), {
      toastEnabled: true,
      toastDisabledTypes: ['comment_mention'],
    });
    expect(channels).not.toContain('toast');
  });

  it('honors the toast opt-out even for HIGH priority', () => {
    const channels = routeNotification(toastingNotification('high'), { toastEnabled: false });
    expect(channels).not.toContain('toast');
  });

  it('defaults to showing toast when no preferences are supplied', () => {
    const channels = routeNotification(toastingNotification());
    expect(channels).toContain('toast');
  });
});
