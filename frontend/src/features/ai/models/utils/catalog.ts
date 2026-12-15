/**
 * Display helpers for the provider-supplied details on a catalog row: the
 * provider's own category, its credit rate and its source-duration limit.
 *
 * All three are optional and today only AudioShake sends them. Each is rendered
 * only when present — an absent rate is "the provider did not say", not "free".
 */

import type { TranslateFn } from '@/i18n';
import { formatNumber } from '@/shared/utils';
import type { ProviderModel } from '../types';

/**
 * `instrumentStemSeparation` → "Instrument stem separation".
 *
 * Provider data rather than a Media Lake enum, so there is no i18n key per value:
 * a category the provider adds tomorrow must read sensibly the day it appears,
 * not as a raw key until someone ships a translation.
 */
export function humanizeCategory(category: string): string {
  const words = category
    .replace(/([a-z\d])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .trim()
    .toLowerCase();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : category;
}

/**
 * A source-duration limit as minutes (5400 → "90 min"): the unit the provider
 * prices in, so the limit and the credits/min rate read against each other.
 * Localised through `Intl` unit formatting rather than a hardcoded suffix.
 */
export function formatLimitMinutes(seconds: number): string {
  return formatNumber(seconds / 60, {
    style: 'unit',
    unit: 'minute',
    unitDisplay: 'short',
    maximumFractionDigits: 1,
  });
}

function formatHourly(perSecond: number): string {
  return formatNumber(perSecond * 3600, {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 2,
  });
}

/**
 * The machine price of a self-hosted model installed on a pool of instance types.
 *
 * `tiers` holds one hourly-rate entry per type. A base rate above the cheapest tier is the
 * type serving right now; otherwise nothing is running (or the cheapest is), and the
 * honest answer is the range plus each type's price.
 */
export function pooledPriceParts(model: ProviderModel, t: TranslateFn): string[] {
  const tiers = Object.entries(model.pricing?.tiers ?? {}).flatMap(([type, card]) =>
    typeof card.perComputeSecond === 'number' && Number.isFinite(card.perComputeSecond)
      ? [[type, card.perComputeSecond] as const]
      : []
  );
  if (tiers.length < 2) return [];
  const rates = tiers.map(([, rate]) => rate);
  const low = Math.min(...rates);
  const high = Math.max(...rates);
  const base = model.pricing?.perComputeSecond;
  const serving =
    typeof base === 'number' && base > low ? tiers.find(([, rate]) => rate === base) : undefined;
  const list = tiers.map(([type, rate]) => `${type} ${formatHourly(rate)}`).join(', ');
  const headline = serving
    ? t('AI_MODELS.MODELS.PRICE_SERVING', { value: formatHourly(serving[1]), type: serving[0] })
    : low === high
      ? t('AI_MODELS.MODELS.PRICE_PER_HOUR', { value: formatHourly(low) })
      : t('AI_MODELS.MODELS.PRICE_RANGE', { from: formatHourly(low), to: formatHourly(high) });
  return [headline, list];
}

/** The present details, in display order, ready to join onto one line. */
export function catalogDetailParts(model: ProviderModel, t: TranslateFn): string[] {
  const parts: string[] = [];
  if (model.category) parts.push(humanizeCategory(model.category));
  if (typeof model.creditsPerMinute === 'number' && Number.isFinite(model.creditsPerMinute)) {
    parts.push(
      t('AI_MODELS.MODELS.CREDITS_PER_MINUTE', { value: formatNumber(model.creditsPerMinute) })
    );
  }
  // A zero or negative limit is not a limit; showing "Max 0 min" would read as
  // "accepts nothing".
  if (
    typeof model.maxDurationSeconds === 'number' &&
    Number.isFinite(model.maxDurationSeconds) &&
    model.maxDurationSeconds > 0
  ) {
    parts.push(
      t('AI_MODELS.MODELS.MAX_DURATION', { value: formatLimitMinutes(model.maxDurationSeconds) })
    );
  }
  parts.push(...pooledPriceParts(model, t));
  return parts;
}
