import { describe, expect, it } from 'vitest';
import {
  isEffectiveWebhookState,
  isWebhookTransition,
  reconcileIntervalMinutes,
  rotationGraceMinutes,
  secondsSince,
  webhookProblemCode,
  webhookReasonText,
  WEBHOOK_REASON_CODES,
} from '../webhook';
import en from '@/i18n/locales/en/settings.json';
import fr from '@/i18n/locales/fr/settings.json';

describe('webhook rules', () => {
  it('rotation grace is ceil(G / 60) with G = 90 + 2 × interval × 60 + 1800 s', () => {
    expect(rotationGraceMinutes(5)).toBe(42); // 2 490 s
    expect(rotationGraceMinutes(60)).toBe(152); // 9 090 s
    expect(rotationGraceMinutes(1)).toBe(34); // 2 010 s
  });

  it('reads the safety-check interval, defaulting what the template would refuse', () => {
    expect(reconcileIntervalMinutes({ reconcileIntervalMinutes: 15 })).toBe(15);
    expect(reconcileIntervalMinutes({})).toBe(5);
    expect(reconcileIntervalMinutes(undefined)).toBe(5);
    expect(reconcileIntervalMinutes({ reconcileIntervalMinutes: 0 })).toBe(5);
    expect(reconcileIntervalMinutes({ reconcileIntervalMinutes: 61 })).toBe(5);
    expect(reconcileIntervalMinutes({ reconcileIntervalMinutes: 2.5 })).toBe(5);
    expect(reconcileIntervalMinutes({ reconcileIntervalMinutes: '5' })).toBe(5);
  });

  it('names the states in which the key rotates and the ones that move on their own', () => {
    expect(
      ['active', 'repairing', 'degraded'].every((s) => isEffectiveWebhookState(s as never))
    ).toBe(true);
    expect(isEffectiveWebhookState('activating')).toBe(false);
    expect(isEffectiveWebhookState('activation_failed')).toBe(false);
    expect(isEffectiveWebhookState(undefined)).toBe(false);
    expect(isWebhookTransition('activating')).toBe(true);
    expect(isWebhookTransition('deactivating')).toBe(true);
    expect(isWebhookTransition('active')).toBe(false);
  });

  it('prefers the activation reason over the error code', () => {
    expect(
      webhookProblemCode({ state: 'activation_failed', lastError: { code: 'A', reason: 'B' } })
    ).toBe('B');
    expect(webhookProblemCode({ state: 'degraded', lastError: { code: 'A' } })).toBe('A');
    expect(webhookProblemCode({ state: 'active' })).toBeUndefined();
  });

  it('counts the seconds since an instant, never below zero', () => {
    const now = Date.parse('2026-11-09T12:00:00Z');
    expect(secondsSince('2026-11-09T11:59:30Z', now)).toBe(30);
    expect(secondsSince('2026-11-09T12:00:05Z', now)).toBe(0);
    expect(secondsSince('not a time', now)).toBeNull();
    expect(secondsSince(undefined, now)).toBeNull();
  });

  it('translates a code with copy and answers undefined for one without', () => {
    const t = (key: string) =>
      key === 'settings:CONNECTORS.WEBHOOK.REASON.DISPATCH_FAILED' ? 'could not start' : '';
    expect(webhookReasonText('DISPATCH_FAILED', t)).toBe('could not start');
    expect(webhookReasonText('UNKNOWN_CODE', t)).toBeUndefined();
    expect(webhookReasonText(undefined, t)).toBeUndefined();
    // i18next answers the key itself when it has no copy.
    expect(webhookReasonText('ACTIVATION_TIMED_OUT', (key) => key)).toBeUndefined();
  });

  it('has EN and FR copy for every reason code', () => {
    for (const lang of [en, fr]) {
      const reasons = lang.CONNECTORS.WEBHOOK.REASON as Record<string, string>;
      for (const code of WEBHOOK_REASON_CODES) expect(reasons[code], code).toBeTruthy();
    }
  });
});
