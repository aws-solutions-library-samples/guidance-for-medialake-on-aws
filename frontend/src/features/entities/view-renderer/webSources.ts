/**
 * webSources — the web pages a web-verified entity was checked against.
 *
 * The web-verified lower-third pipeline writes four flat metadata keys at
 * creation (`webSources`, `webSearchedAt`, `webClassification`,
 * `webConfidence`). They are entity metadata, not schema fields, so nothing
 * validated them on the way in: every value here is read as untrusted. A URL
 * becomes a link only when it parses and uses `http:` or `https:`, so a
 * `javascript:` or `data:` value can never be rendered as an `href`.
 */

import { logger } from '@/utils/logger';

export interface WebSource {
  url: string;
  title: string;
  /** The hostname without a leading `www.`. */
  site: string;
  /** An ISO date-time, present only when the stored value parses as a date. */
  publishedAt?: string;
}

/** The metadata keys the Sources section owns, so generic lists can skip them. */
export const WEB_SOURCE_METADATA_KEYS = [
  'webSources',
  'webSearchedAt',
  'webClassification',
  'webConfidence',
] as const;

const MAX_SOURCES = 3;
const MAX_TITLE_LENGTH = 300;

/** Entities whose dropped sources were already reported, so a re-render logs nothing new. */
const reportedEntities = new Set<string>();

function parseHttpUrl(value: unknown): URL | null {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url : null;
  } catch {
    return null;
  }
}

function validDate(value: unknown): string | null {
  if (typeof value !== 'string' || value.trim() === '') return null;
  return Number.isNaN(Date.parse(value)) ? null : value;
}

function toWebSource(raw: unknown): WebSource | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const url = parseHttpUrl(record.url);
  if (!url) return null;
  const site = url.hostname.replace(/^www\./, '');
  const title =
    typeof record.title === 'string' &&
    record.title.trim() !== '' &&
    record.title.trim().length <= MAX_TITLE_LENGTH
      ? record.title.trim()
      : url.hostname;
  const publishedAt = validDate(record.publishedAt);
  return publishedAt ? { url: url.href, title, site, publishedAt } : { url: url.href, title, site };
}

/**
 * The entity's web sources: at most three, http(s) only, duplicates dropped.
 * Anything that is not an array reads as no sources.
 */
export function readWebSources(
  metadata: Record<string, unknown> | null | undefined,
  entityId?: string
): WebSource[] {
  const raw = metadata?.webSources;
  if (!Array.isArray(raw)) return [];
  const sources: WebSource[] = [];
  const seen = new Set<string>();
  let dropped = 0;
  for (const entry of raw) {
    const source = toWebSource(entry);
    if (!source || seen.has(source.url)) {
      dropped += 1;
      continue;
    }
    seen.add(source.url);
    if (sources.length < MAX_SOURCES) sources.push(source);
  }
  const reportKey = entityId ?? '';
  if (dropped > 0 && !reportedEntities.has(reportKey)) {
    reportedEntities.add(reportKey);
    logger.debug('[EntityWebSources] dropped invalid sources', { entityId, dropped });
  }
  return sources;
}

/** When the name and type were checked with web search, or null when unknown. */
export function readWebSearchedAt(
  metadata: Record<string, unknown> | null | undefined
): string | null {
  return validDate(metadata?.webSearchedAt);
}
