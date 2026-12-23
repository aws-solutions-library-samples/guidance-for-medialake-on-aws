/**
 * Pure reading of the technical shape (assets `domain/technical.py`) for the Technical
 * table: `video` is one object, `audio` and `text` are lists, bit rates are bit/s.
 *
 * The asset read hands DynamoDB numbers back as strings on some paths, so every number
 * goes through `coerceFieldNumber`. Nothing here branches on a provider name.
 */

import {
  coerceFieldNumber,
  formatBitrate,
  formatFieldValue,
  formatSampleRate,
  humanizeFieldLabel,
  formatOfKey,
  type FieldFormat,
  type FormatSource,
} from '@/shared/utils/fieldValue';
import type {
  ChannelDetail,
  ProviderFacts,
  TechnicalEntry,
  TechnicalShape,
} from '../../../types/asset.types';

function isObject(value: unknown): value is Record<string, unknown> {
  return value != null && typeof value === 'object' && !Array.isArray(value);
}

function entries(value: unknown): TechnicalEntry[] {
  return Array.isArray(value) ? value.filter(isObject).map((v) => v as TechnicalEntry) : [];
}

/**
 * The technical shape of a representation's `technical` map, or null when it carries
 * none of `video`, `audio` or `text` (a thumbnail, a document, a pre-shape row).
 */
export function readTechnicalShape(
  technical: Record<string, unknown> | undefined | null
): TechnicalShape | null {
  if (!technical) return null;
  const video = isObject(technical.video) ? (technical.video as TechnicalEntry) : null;
  const audio = entries(technical.audio);
  const text = entries(technical.text);
  if (!video && audio.length === 0 && text.length === 0) return null;
  const general = isObject(technical.general) ? technical.general : null;
  return { general, video, audio, text };
}

function num(value: unknown): number | null {
  return coerceFieldNumber(value);
}

/** `1920×1080 · 29.97 fps · progressive`, from the parts the entry has. */
export function videoSummary(video: TechnicalEntry): string {
  const parts: string[] = [];
  const width = num(video.width);
  const height = num(video.height);
  if (width !== null && height !== null) parts.push(`${width}×${height}`);
  const fps = num(video.frameRate);
  if (fps !== null) parts.push(`${Number(fps.toFixed(3))} fps`);
  if (typeof video.scanType === 'string' && video.scanType) {
    parts.push(video.scanType.toLowerCase());
  }
  return parts.join(' · ');
}

/** The channel positions in index order (`L R`), from declared channel detail. */
export function channelPositions(detail: ChannelDetail[] | null | undefined): string {
  return [...(detail ?? [])]
    .sort((a, b) => a.index - b.index)
    .map((item) => item.position)
    .filter((position): position is string => Boolean(position))
    .join(' ');
}

/** `48 kHz · 2 ch · L R`, from the parts the entry has. */
export function audioSummary(audio: TechnicalEntry): string {
  const parts: string[] = [];
  const rate = num(audio.samplingRate);
  if (rate !== null) parts.push(formatSampleRate(rate));
  const channels = num(audio.channels);
  if (channels !== null) parts.push(`${channels} ch`);
  const positions = channelPositions(audio.channelsDetail);
  if (positions) parts.push(positions);
  else if (typeof audio.channelLayout === 'string' && audio.channelLayout) {
    parts.push(audio.channelLayout);
  }
  return parts.join(' · ');
}

/** Whether an audio entry declares (or detects) a dialogue channel. Never from position. */
export function hasDialogue(audio: TechnicalEntry): boolean {
  return (audio.channelsDetail ?? []).some((item) => item.content === 'dialogue');
}

/** An entry's bit rate as `5.7 Mbps`, or null. */
export function entryBitRate(entry: TechnicalEntry): string | null {
  const bitRate = num(entry.bitRate);
  return bitRate !== null && bitRate > 0 ? formatBitrate(bitRate) : null;
}

/** The codec label: `codec` (`video/h264`) or the tool's `format`. */
export function entryCodec(entry: TechnicalEntry): string | null {
  if (typeof entry.codec === 'string' && entry.codec) return entry.codec;
  if (typeof entry.format === 'string' && entry.format) return entry.format;
  return null;
}

/** The general block's segment duration in seconds, or null. */
export function segmentDuration(shape: TechnicalShape): number | null {
  const value = shape.general?.segmentDurationSeconds;
  const seconds = num(value);
  return seconds !== null && seconds > 0 ? seconds : null;
}

function factValue(value: unknown, format?: FieldFormat): string {
  if (value == null) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  return formatFieldValue(value, format);
}

/** The key/value rows of a facts object's `data`, in the provider's order. */
export function providerFactRows(
  facts: ProviderFacts,
  /** Where a key's format comes from, most specific first; a key none declares has none. */
  sources: readonly FormatSource[] = []
): Array<[string, string]> {
  const data = facts.data && typeof facts.data === 'object' ? facts.data : {};
  return Object.entries(data)
    .map(([key, value]): [string, string] => [
      humanizeFieldLabel(key),
      factValue(value, formatOfKey(key, ...sources)),
    ])
    .filter(([, value]) => value !== '');
}

/**
 * The `general` keys the summary shows, in this order, with the unit of each.
 *
 * The rendition `general` probe is a fixed data shape written by the service (no block governs
 * it), so this table is the data model: the unit is part of what the key IS, not a guess from
 * its name. A key with no unit is text or a plain count.
 */
const GENERAL_FORMATS: ReadonlyArray<readonly [string, FieldFormat]> = [
  ['format', { type: 'string' }],
  ['durationSeconds', { type: 'number', unit: 'seconds' }],
  ['avgBitRate', { type: 'number', unit: 'bps' }],
  ['maxBitRate', { type: 'number', unit: 'bps' }],
  ['videoTrackCount', { type: 'integer', unit: 'plain' }],
  ['audioTrackCount', { type: 'integer', unit: 'plain' }],
  ['textTrackCount', { type: 'integer', unit: 'plain' }],
];

/** Spec rows from a rendition's `general` block (primitive values only). */
export function generalRows(general: Record<string, unknown> | null | undefined) {
  if (!general) return [];
  return GENERAL_FORMATS.filter(([key]) => {
    const value = general[key];
    return value != null && ['string', 'number', 'boolean'].includes(typeof value);
  }).map(([key, format]): [string, string] => [
    humanizeFieldLabel(key),
    formatFieldValue(general[key], format),
  ]);
}
