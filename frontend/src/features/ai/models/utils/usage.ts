/**
 * Rendering measured usage — whichever units an invocation actually billed on.
 *
 * A single "tokens" column cannot describe this platform's work. A transcription
 * consumes no tokens and is billed per second of audio; an image job per image; a
 * rerank per query. Summing input + output tokens and printing the result showed
 * `0` for all of them, which reads as "this call did nothing" for work that was
 * really charged for — the display twin of the accounting bug where the same zero
 * was priced as free.
 *
 * So usage is rendered from the units that are PRESENT. Absent means not measured
 * and is omitted rather than shown as zero.
 */

import type { UsageQuantities } from '../types';

/** One unit's contribution, ready to render. */
export interface UsagePart {
  /** i18n key under `AI_MODELS.USAGE.UNITS`. */
  key: string;
  value: number;
}

/**
 * The units to show, in a stable order, most significant first.
 *
 * Tokens are combined into one figure because that is how a reader thinks about a
 * text turn, but cached tokens stay separate: they are billed at a different rate,
 * and folding them in would hide the thing prompt caching is meant to change.
 */
export function usageParts(usage: UsageQuantities | undefined): UsagePart[] {
  if (!usage) return [];
  const parts: UsagePart[] = [];

  const tokens = (usage.inputTokens ?? 0) + (usage.outputTokens ?? 0);
  if (usage.inputTokens !== undefined || usage.outputTokens !== undefined) {
    parts.push({ key: 'TOKENS', value: tokens });
  }
  const cached = (usage.cacheReadTokens ?? 0) + (usage.cacheWriteTokens ?? 0);
  if (cached > 0) parts.push({ key: 'CACHED_TOKENS', value: cached });

  // Speech tokens stay separate for the same reason cached ones do: a speech-to-speech
  // model is billed up to 57x more for them than for text, so folding them into the
  // token figure would make two very differently priced turns look identical.
  const speech = (usage.speechInputTokens ?? 0) + (usage.speechOutputTokens ?? 0);
  if (speech > 0) parts.push({ key: 'SPEECH_TOKENS', value: speech });

  const simple: [keyof UsageQuantities, string][] = [
    ['images', 'IMAGES'],
    ['megapixels', 'MEGAPIXELS'],
    ['inferenceSteps', 'STEPS'],
    ['audioSeconds', 'AUDIO_SECONDS'],
    ['videoSeconds', 'VIDEO_SECONDS'],
    ['characters', 'CHARACTERS'],
    ['computeSeconds', 'COMPUTE_SECONDS'],
    // Provider credits (AudioShake): the provider's own currency, shown as credits
    // and never presented as money.
    ['credits', 'CREDITS'],
    ['outputs', 'OUTPUTS'],
    ['requests', 'REQUESTS'],
  ];
  for (const [unit, key] of simple) {
    const value = usage[unit];
    if (value !== undefined) parts.push({ key, value });
  }

  return parts;
}

/** Total tokens across every token unit, for sorting a usage column. */
export function totalTokens(usage: UsageQuantities | undefined): number {
  if (!usage) return 0;
  return (
    (usage.inputTokens ?? 0) +
    (usage.outputTokens ?? 0) +
    (usage.speechInputTokens ?? 0) +
    (usage.speechOutputTokens ?? 0) +
    (usage.cacheReadTokens ?? 0) +
    (usage.cacheWriteTokens ?? 0)
  );
}
