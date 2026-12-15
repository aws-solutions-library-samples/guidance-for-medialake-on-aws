/**
 * DocumentRenderer — render ONE document a pipeline step persisted.
 *
 * The renderer is driven entirely by the document's own `kind`, which the API
 * derives from the object's content type (falling back to its extension). That
 * is the whole point of the generic document contract: this component does not
 * know, and must not know, which node types produce which files. A node that
 * starts emitting WAVs tomorrow renders as audio here with no client change.
 *
 * Two delivery shapes come off the wire, never both:
 *   - `inline` — small text/JSON, already in the response body.
 *   - `url`    — a short-lived presigned URL (media, or oversize text/JSON).
 *
 * `other` is an honest handoff, not a failure: the type is unknown, so the file
 * opens in a new tab instead of being forced into a viewer that would render
 * garbage.
 */

import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { CodeEditor } from '@/shared/components/editor';
import { CopyTextButton, DownloadTextButton } from '@/shared/components/structured';
import { useOmakasePlayer } from '@/shared/player';
import { formatBytes, formatStructured } from './stepInspectorModel';
import type { StepDocument } from '../api/executions';

export interface DocumentRendererProps {
  document: StepDocument;
  /** Max pixel height of scrollable text/JSON bodies and media. */
  maxHeight?: number;
}

export function DocumentRenderer({ document, maxHeight = 384 }: DocumentRendererProps) {
  const { t } = useI18n('workflows');
  const size = formatBytes(document.sizeBytes);

  return (
    <div className="space-y-2" data-testid="document-renderer" data-kind={document.kind}>
      <div className="flex flex-wrap items-center gap-2 text-xs text-text-secondary">
        <Badge variant="default">{document.kind}</Badge>
        {document.contentType && (
          <span className="font-mono" data-testid="document-content-type">
            {document.contentType}
          </span>
        )}
        {size && <span data-testid="document-size">{size}</span>}
      </div>
      <DocumentBody document={document} maxHeight={maxHeight} t={t} />
    </div>
  );
}

// Body

type Translate = ReturnType<typeof useI18n>['t'];

/** Editor line height ≈18px + chrome; small payloads get a short editor.
 * The caller's `maxHeight` is a hard cap — it wins over the 72px floor. */
function editorHeight(text: string, maxHeight: number): number {
  const lines = text.split('\n').length;
  return Math.min(maxHeight, Math.max(72, lines * 18 + 16));
}

/** A file name for a saved JSON document, without doubling an extension the label has. */
function jsonFileName(label: string | undefined): string {
  const base = (label || 'document').replace(/[\\/:*?"<>|]+/g, '_');
  return base.toLowerCase().endsWith('.json') ? base : `${base}.json`;
}

function DocumentBody({
  document,
  maxHeight,
  t,
}: {
  document: StepDocument;
  maxHeight: number;
  t: Translate;
}) {
  const { kind, inline, url, label } = document;

  // A document with neither payload nor URL cannot be shown. The API omits
  // documents that no longer resolve, so this is a defensive branch — but it
  // must say "unavailable" rather than render an empty box that reads like the
  // node produced nothing.
  if (inline === undefined && !url) {
    return (
      <p className="py-2 text-sm italic text-text-secondary" data-testid="document-unavailable">
        {t('PIPELINES.EXECUTIONS.DETAIL.DOCUMENT_UNAVAILABLE')}
      </p>
    );
  }

  switch (kind) {
    case 'image':
      return (
        <img
          src={url}
          alt={label}
          className="mx-auto rounded-md"
          style={{ maxHeight }}
          data-testid="document-image"
        />
      );

    case 'video':
      return <DocumentVideoPlayer url={url!} maxHeight={maxHeight} label={label} />;

    case 'audio':
      return (
        <audio
          src={url}
          controls
          preload="metadata"
          className="w-full"
          data-testid="document-audio"
        >
          <track kind="captions" />
        </audio>
      );

    case 'structured': {
      // Oversize JSON arrives as a URL instead of a body — offer the file
      // rather than pretending there is nothing to see.
      if (inline === undefined) {
        return <OpenInNewTab url={url!} label={label} t={t} />;
      }
      // Monaco (read-only, lazy) instead of a raw <pre>: step outputs are
      // JSON/semi-structured and unreadable without highlighting and folding.
      const formatted = formatStructured(inline);
      return (
        <div data-testid="document-json" className="space-y-1.5">
          {/* The masked text, so what is copied or saved is what is shown — the
              way to take an output away and use it as test input. */}
          <div className="flex justify-end gap-1.5">
            <CopyTextButton text={formatted} data-testid="document-copy" />
            <DownloadTextButton
              text={formatted}
              filename={jsonFileName(label)}
              mimeType="application/json"
              data-testid="document-download"
            />
          </div>
          <CodeEditor
            value={formatted}
            language="json"
            readOnly
            height={editorHeight(formatted, maxHeight)}
            ariaLabel={label || t('PIPELINES.EXECUTIONS.DETAIL.DOCUMENT_JSON_LABEL')}
          />
        </div>
      );
    }

    case 'text':
      if (inline === undefined) {
        return <OpenInNewTab url={url!} label={label} t={t} />;
      }
      return (
        <pre
          className="overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--surface-bg)] p-2 font-mono text-xs text-text"
          style={{ maxHeight }}
          data-testid="document-text"
        >
          {String(inline)}
        </pre>
      );

    default:
      return <OpenInNewTab url={url!} label={label} t={t} />;
  }
}

/**
 * The honest handoff for anything not natively renderable, PDFs included.
 * `rel="noreferrer"` keeps the presigned URL out of the next page's Referer.
 */
function OpenInNewTab({ url, label, t }: { url: string; label?: string; t: Translate }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-primary transition-colors hover:bg-surface-bg-hover"
      data-testid="document-open"
    >
      {t('PIPELINES.EXECUTIONS.DETAIL.DOCUMENT_OPEN', { label: label ?? '' })}
    </a>
  );
}

/**
 * DocumentVideoPlayer — a persisted video artifact, played through Omakase.
 *
 * `theme: 'default'` gives the library's full chroming, the same player used on
 * the asset-detail surface, so a video artifact plays identically wherever it is
 * shown. The module loads on demand and this instance unmounts with the inspector,
 * so no card-player slot is needed. The `data-testid="document-video"` wrapper is
 * preserved for the inspector's tests.
 */
function DocumentVideoPlayer({
  url,
  maxHeight,
  label,
}: {
  url: string;
  maxHeight: number;
  label?: string;
}) {
  const playerId = `document-video-${url}`;
  const { containerRef } = useOmakasePlayer({ url, playerId, theme: 'default', autoPlay: false });

  return (
    <div className="w-full rounded-md" style={{ maxHeight }} data-testid="document-video">
      <div id={playerId} ref={containerRef} className="h-full w-full" aria-label={label} />
    </div>
  );
}
