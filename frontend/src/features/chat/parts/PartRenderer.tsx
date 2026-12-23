/**
 * PartRenderer and the part cards that need no API.
 *
 * Each part renders inside its own `PartErrorBoundary`, so one malformed part
 * cannot blank the message around it. A part type with no renderer shows
 * `UnsupportedPart`. Text renders as Markdown (the TextPart), and
 * content the run did not record shows "Content wasn't recorded".
 */
import { Component, createElement, type ErrorInfo, type ReactNode } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { Badge, ProgressBar, Surface } from '@/shared/components/ui/primitives';
import { ChatAssetCard } from '../runtime/ChatAssetCard';
import { logger } from '@/utils/logger';
import { type MessagePart, type PartProps, resolvePart } from './partRegistry';

// ---------------------------------------------------------------------------
// Error boundary
// ---------------------------------------------------------------------------

interface BoundaryState {
  failed: boolean;
}

export class PartErrorBoundary extends Component<
  { part: MessagePart; children: ReactNode },
  BoundaryState
> {
  state: BoundaryState = { failed: false };

  static getDerivedStateFromError(): BoundaryState {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // The part id and type only: a payload may carry content.
    logger.error('[Chat] A message part failed to render', {
      partId: this.props.part.id,
      partType: this.props.part.type,
      error: error.message,
      componentStack: info.componentStack,
    });
  }

  render() {
    if (this.state.failed) return <UnsupportedPart part={this.props.part} />;
    return this.props.children;
  }
}

/** Render one part through the registry. */
export function PartRenderer({ part }: PartProps) {
  return (
    <PartErrorBoundary part={part}>
      {createElement(resolvePart(part) ?? UnsupportedPart, { part })}
    </PartErrorBoundary>
  );
}

// ---------------------------------------------------------------------------
// Cards
// ---------------------------------------------------------------------------

export function UnsupportedPart({ part }: PartProps) {
  const { t } = useI18n(['chat']);
  return (
    <Surface role="note" className="rounded-lg px-3 py-2 text-sm" data-part-type={part.type}>
      {t('chat:PARTS.UNSUPPORTED', {
        defaultValue: "This content can't be shown here yet ({{type}}).",
        type: part.type,
      })}
    </Surface>
  );
}

const asString = (v: unknown): string => (typeof v === 'string' ? v : '');

export function TextPart({ part }: PartProps) {
  const { t } = useI18n(['chat']);
  const text = asString(part.payload.text);
  if (part.payload.recorded === false) {
    return (
      <p className="text-sm italic opacity-70">
        {t('chat:PARTS.NOT_RECORDED', { defaultValue: "Content wasn't recorded." })}
      </p>
    );
  }
  return <p className="whitespace-pre-wrap text-sm">{text}</p>;
}

export function AssetPart({ part }: PartProps) {
  const assetId = asString(part.payload.assetId);
  if (!assetId) return <UnsupportedPart part={part} />;
  return <ChatAssetCard assetId={assetId} />;
}

export function AssetCollectionPart({ part }: PartProps) {
  const { t } = useI18n(['chat']);
  const ids = Array.isArray(part.payload.assetIds)
    ? (part.payload.assetIds as unknown[]).map(String)
    : [];
  return (
    <Surface className="rounded-lg p-3">
      <p className="mb-2 text-sm font-medium">{asString(part.payload.title)}</p>
      <p className="mb-2 text-xs opacity-70">
        {t('chat:PARTS.ASSET_COUNT', { defaultValue: '{{count}} assets', count: ids.length })}
      </p>
      <div className="flex flex-wrap gap-2">
        {ids.slice(0, 6).map((id) => (
          <ChatAssetCard key={id} assetId={id} />
        ))}
      </div>
    </Surface>
  );
}

export function CitationPart({ part }: PartProps) {
  const title = asString(part.payload.title);
  const excerpt = asString(part.payload.excerpt);
  return (
    <Surface className="rounded-lg px-3 py-2 text-sm" title={excerpt || undefined}>
      <Badge variant="default">{asString(part.payload.sourceType)}</Badge> <span>{title}</span>
    </Surface>
  );
}

export function TimelineRangePart({ part }: PartProps) {
  const assetId = asString(part.payload.assetId);
  const start = Number(part.payload.start ?? 0);
  const end = Number(part.payload.end ?? 0);
  const fmt = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  return (
    <Surface className="rounded-lg px-3 py-2 text-sm">
      <Link to="/assets/$assetId" params={{ assetId }}>
        {asString(part.payload.label) || assetId} · {fmt(start)}–{fmt(end)}
      </Link>
    </Surface>
  );
}

export function SearchResultsPart({ part }: PartProps) {
  const { t } = useI18n(['chat']);
  const items = Array.isArray(part.payload.items)
    ? (part.payload.items as Array<Record<string, unknown>>)
    : [];
  return (
    <Surface className="rounded-lg p-3 text-sm">
      <p className="mb-2">
        {t('chat:PARTS.SEARCH_RESULTS', {
          defaultValue: '{{total}} results for “{{query}}”',
          total: Number(part.payload.total ?? items.length),
          query: asString(part.payload.query),
        })}
      </p>
      <div className="flex flex-wrap gap-2">
        {items.slice(0, 6).map((item, i) => {
          const id = asString(item.assetId);
          return id ? (
            <ChatAssetCard key={id} assetId={id} />
          ) : (
            <span key={i}>{asString(item.title)}</span>
          );
        })}
      </div>
    </Surface>
  );
}

export function TranscriptPart({ part }: PartProps) {
  const segments = Array.isArray(part.payload.segments)
    ? (part.payload.segments as Array<Record<string, unknown>>)
    : [];
  return (
    <Surface className="max-h-48 overflow-y-auto rounded-lg p-3 text-sm">
      {segments.slice(0, 50).map((s, i) => (
        <p key={i}>{asString(s.text)}</p>
      ))}
    </Surface>
  );
}

export function ProgressPart({ part }: PartProps) {
  const fraction = typeof part.payload.fraction === 'number' ? part.payload.fraction : undefined;
  const label = asString(part.payload.label);
  return (
    <div className="text-sm">
      {fraction === undefined ? (
        <span>{label}</span>
      ) : (
        <ProgressBar label={label} value={Math.round(fraction * 100)} />
      )}
    </div>
  );
}

export function ErrorPart({ part }: PartProps) {
  return (
    <Surface role="alert" className="rounded-lg px-3 py-2 text-sm">
      <Badge variant="danger">{asString(part.payload.code)}</Badge> {asString(part.payload.message)}
    </Surface>
  );
}
