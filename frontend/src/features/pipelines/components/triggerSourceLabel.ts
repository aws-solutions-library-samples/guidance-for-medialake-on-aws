/**
 * Friendly display for an execution's `triggerSource`.
 *
 * The stored value is a machine key minted by the trigger worker as
 * `"{event source}/{detail-type}"` — e.g. `media-lake.connectors/ObjectIngested`.
 * That is the right thing to PERSIST (the `trigger_source` filter matches on it
 * exactly, and existing rows carry it), and the wrong thing to show a user: the
 * executions table read "media-lake.connectors/ObjectIngested" in a narrow
 * column.
 *
 * So the value is formatted for display only, and derived rather than mapped:
 * the domain is the event source with its `media-lake.` namespace dropped, and
 * the event is the detail-type split on case boundaries. That covers every
 * current and future event without a lookup table to fall out of date — the cost
 * is that it cannot know a domain-specific nicety, which is why the raw value
 * stays available as a tooltip.
 */

/** Namespace every Media Lake event source carries. */
const SOURCE_NAMESPACE = 'media-lake.';

/** `ObjectIngested` → `Object ingested`; `AssetCreated` → `Asset created`. */
function humanizeEventName(detailType: string): string {
  const spaced = detailType
    // camelCase / PascalCase boundaries, including acronym runs (`APIKey` →
    // `API Key`), then punctuation used as separators.
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
    .replace(/[._-]+/g, ' ')
    .trim();
  if (!spaced) return '';
  // Sentence case: only the first word is capitalised, so it reads as a phrase
  // rather than a Title Cased label competing with the domain.
  const [first, ...rest] = spaced.split(/\s+/);
  return [first, ...rest.map((w) => (w === w.toUpperCase() ? w : w.toLowerCase()))].join(' ');
}

/** `media-lake.connectors` → `Connectors`; `aws.scheduler` → `Aws scheduler`. */
function humanizeDomain(source: string): string {
  const bare = source.startsWith(SOURCE_NAMESPACE) ? source.slice(SOURCE_NAMESPACE.length) : source;
  const spaced = bare.replace(/[._-]+/g, ' ').trim();
  if (!spaced) return '';
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export interface TriggerSourceDisplay {
  /** What to render. Empty string when there is nothing to show. */
  label: string;
  /** The raw stored value, for a tooltip — never lost to formatting. */
  title: string;
}

/**
 * Format a stored trigger source for display.
 *
 * Unrecognised shapes are passed through rather than mangled: a value that is
 * not `source/detail-type` is shown as-is, because guessing at it would be worse
 * than showing what was recorded.
 */
export function formatTriggerSource(raw: string | null | undefined): TriggerSourceDisplay {
  const value = (raw ?? '').trim();
  if (!value) return { label: '', title: '' };

  const slash = value.indexOf('/');
  if (slash <= 0 || slash === value.length - 1) {
    // Not a `source/detail-type` pair. A bare token (`manual`,
    // `SomethingHappened`) is worth humanizing; anything carrying its own
    // separators is passed through VERBATIM, because reformatting a shape we do
    // not understand mangles it (`media-lake.assets/` is not "Media lake assets").
    const looksLikeSingleToken = !/[./]/.test(value);
    const single = looksLikeSingleToken ? humanizeEventName(value) || value : value;
    return { label: single, title: value };
  }

  const domain = humanizeDomain(value.slice(0, slash));
  const event = humanizeEventName(value.slice(slash + 1));
  if (!domain) return { label: event || value, title: value };
  if (!event) return { label: domain, title: value };

  // "Connectors — Object ingested": domain first, because that is what a user
  // scanning the column is grouping by.
  return { label: `${domain} — ${event}`, title: value };
}
