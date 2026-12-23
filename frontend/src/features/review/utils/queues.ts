/**
 * Queue and claim rules shared by the review UI.
 *
 * The bounds mirror the Review Service's request models; the server stays authoritative.
 */

import type { QueueInput, Review } from '../types/review';

/** The built-in queue identity reviews go to (the Review Service's `IDENTITY_QUEUE_ID`). */
export const IDENTITY_QUEUE_ID = 'identity';

export const MIN_LEASE_MINUTES = 5;
export const MAX_LEASE_MINUTES = 480;
export const MAX_GRACE_HOURS = 720;

/** How often an open review renews its holder's claim (the shortest lease is five). */
export const CLAIM_HEARTBEAT_MS = 2 * 60 * 1000;

/** Whether the review's claim has not expired yet. */
export function claimIsLive(review: Review, now: Date = new Date()): boolean {
  return Boolean(review.claim && new Date(review.claim.expiresAt) > now);
}

/** Empty (defer) or a number of hours from 0 to {@link MAX_GRACE_HOURS}. */
export function graceInvalid(value: string): boolean {
  if (value.trim() === '') return false;
  const hours = Number(value);
  return Number.isNaN(hours) || hours < 0 || hours > MAX_GRACE_HOURS;
}

export interface QueueFormValues {
  name: string;
  description: string;
  lease: string;
  grace: string;
}

export interface QueueFormErrors {
  name?: string;
  lease?: string;
  grace?: string;
}

/** Validate the queue settings form; the input to send, or the errors to show. */
export function validateQueueForm(
  form: QueueFormValues,
  required: string,
  leaseMessage: string,
  graceMessage: string
): { input?: QueueInput; errors: QueueFormErrors } {
  const errors: QueueFormErrors = {};
  if (!form.name.trim()) errors.name = required;
  const lease = Number(form.lease);
  if (!Number.isInteger(lease) || lease < MIN_LEASE_MINUTES || lease > MAX_LEASE_MINUTES) {
    errors.lease = leaseMessage;
  }
  if (graceInvalid(form.grace)) errors.grace = graceMessage;
  if (Object.keys(errors).length > 0) return { errors };
  return {
    errors,
    input: {
      name: form.name.trim(),
      description: form.description.trim(),
      claimLeaseMinutes: lease,
      overdueGraceHours: form.grace.trim() === '' ? null : Number(form.grace),
    },
  };
}
