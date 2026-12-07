/**
 * TextDocumentViewer Component
 *
 * Renders text-document viewing proxies (registered by the backend
 * default-text-pipeline / text-proxy node) formatted by what the proxy
 * actually is:
 *
 * - Markdown → rendered via react-markdown + GFM, with a Rendered/Raw toggle
 * - JSON / JSONL → pretty-printed monospace
 * - CSV → a real table (RFC-4180-ish parsing, row-capped for the DOM)
 * - everything else (txt, captions, html/xml shown as source) → monospace
 *   text with line numbers
 *
 * HTML and XML are deliberately shown as SOURCE, never injected into the DOM:
 * an asset is tenant-supplied content, and rendering its markup would be an
 * XSS surface. react-markdown likewise runs without a raw-HTML plugin, so
 * embedded HTML in markdown stays inert text.
 *
 * Long documents render in line chunks with a "show more" control rather than
 * mounting the whole proxy at once — the proxy size ceiling is 25 MiB, which
 * is far beyond what one DOM paint should hold.
 */

import { useEffect, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { Check, Copy, Eye, FileCode, Loader2 } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import type { PlayerProps } from '../../../types/player.types';
import { parseCsv, prettyJson, textKindForFormat } from './textFormats';

/** Lines mounted per chunk; "show more" reveals the next chunk. */
const LINE_CHUNK = 2000;
/** CSV rows mounted at most — beyond this the table is a truncated view. */
const MAX_CSV_ROWS = 500;

/** Monospace line block with line numbers (chunked). */
function PlainLines({ text }: { text: string }) {
  const { t } = useI18n(['assets']);
  const [visibleLines, setVisibleLines] = useState(LINE_CHUNK);
  const lines = useMemo(() => text.split('\n'), [text]);
  const shown = lines.slice(0, visibleLines);

  return (
    <div className="flex min-w-max">
      <div
        className={clsx(
          'flex-shrink-0 py-4 pr-2 text-right select-none',
          'bg-surface/50 text-text-secondary'
        )}
        aria-hidden="true"
      >
        {shown.map((_, index) => (
          <div key={index} className="px-4 text-sm font-mono leading-6">
            {index + 1}
          </div>
        ))}
      </div>
      <div className="flex-1 py-4 px-4">
        <pre className="text-sm font-mono leading-6 text-text whitespace-pre">
          {shown.join('\n')}
        </pre>
        {lines.length > visibleLines && (
          <button
            type="button"
            onClick={() => setVisibleLines((prev) => prev + LINE_CHUNK)}
            className={clsx(
              'mt-4 px-4 py-2 rounded-lg text-sm',
              'bg-overlay-light hover:bg-overlay-light/80 text-text',
              'transition-colors duration-150',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            {t('PLAYER.SHOW_MORE_LINES', {
              count: Math.min(LINE_CHUNK, lines.length - visibleLines),
            })}
          </button>
        )}
      </div>
    </div>
  );
}

/** CSV table view. */
function CsvTable({ text }: { text: string }) {
  const { t } = useI18n(['assets']);
  const { rows, truncated } = useMemo(() => parseCsv(text, MAX_CSV_ROWS), [text]);
  if (rows.length === 0) return <PlainLines text={text} />;
  const [header, ...body] = rows;

  return (
    <div className="p-4">
      <table className="text-sm border-collapse">
        <thead>
          <tr>
            {header.map((cell, i) => (
              <th
                key={i}
                className={clsx(
                  'px-3 py-2 text-left font-semibold whitespace-nowrap',
                  'text-text bg-surface border-b border-border sticky top-0'
                )}
              >
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((cells, r) => (
            <tr key={r} className="odd:bg-overlay-light/30">
              {cells.map((cell, c) => (
                <td key={c} className="px-3 py-1.5 text-text align-top border-b border-border/40">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {truncated && (
        <p className="mt-3 text-sm text-text-secondary">
          {t('PLAYER.CSV_ROWS_TRUNCATED', { count: MAX_CSV_ROWS })}
        </p>
      )}
    </div>
  );
}

/** Rendered markdown (GFM, no raw HTML — see module docstring). */
function MarkdownView({ text }: { text: string }) {
  return (
    <div
      className={clsx(
        'p-6 max-w-3xl text-text text-sm leading-6',
        // Semantic typography for the rendered document, tokens only.
        '[&_h1]:text-2xl [&_h1]:font-bold [&_h1]:mt-6 [&_h1]:mb-3',
        '[&_h2]:text-xl [&_h2]:font-semibold [&_h2]:mt-5 [&_h2]:mb-2',
        '[&_h3]:text-lg [&_h3]:font-semibold [&_h3]:mt-4 [&_h3]:mb-2',
        '[&_p]:my-2 [&_ul]:list-disc [&_ul]:pl-6 [&_ol]:list-decimal [&_ol]:pl-6',
        '[&_li]:my-0.5 [&_blockquote]:border-l-2 [&_blockquote]:border-border',
        '[&_blockquote]:pl-4 [&_blockquote]:text-text-secondary',
        '[&_code]:font-mono [&_code]:text-[0.9em] [&_code]:bg-overlay-light [&_code]:px-1 [&_code]:rounded',
        '[&_pre]:bg-overlay-light [&_pre]:p-3 [&_pre]:rounded-lg [&_pre]:overflow-x-auto',
        '[&_pre_code]:bg-transparent [&_pre_code]:px-0',
        '[&_a]:text-primary [&_a]:underline',
        '[&_table]:border-collapse [&_th]:border [&_th]:border-border [&_th]:px-2 [&_th]:py-1',
        '[&_td]:border [&_td]:border-border [&_td]:px-2 [&_td]:py-1',
        '[&_hr]:border-border [&_hr]:my-4'
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // Tenant-document links must not navigate the app tab or hand the
          // opener to the target. react-markdown's default urlTransform
          // already strips javascript:/data: schemes; this covers the rest.
          a: ({ children, href }) => (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

export default function TextDocumentViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);
  const [text, setText] = useState<string>('');
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [showRaw, setShowRaw] = useState(false);

  // The proxy format is the routing signal PlayerContainer used to get here;
  // the filename extension is the fallback for assets constructed without it.
  const format =
    asset.proxyFormat || (asset.name.includes('.') ? asset.name.split('.').pop()! : 'txt');
  const kind = textKindForFormat(format);

  useEffect(() => {
    let mounted = true;

    const fetchText = async () => {
      // No playable URL — the asset has no managed proxy (pipeline not run, or
      // connector-only bytes). fetch('') would GET the SPA's own index.html
      // and present it as the document, which is worse than an honest error.
      if (!asset.url) {
        setError(t('PLAYER.NO_PREVIEWABLE_FILE'));
        setIsLoading(false);
        return;
      }
      try {
        setIsLoading(true);
        setError(null);
        const response = await fetch(asset.url);
        if (!response.ok) {
          throw new Error(`Failed to fetch: ${response.statusText}`);
        }
        const body = await response.text();
        if (mounted) {
          setText(body);
          setIsLoading(false);
        }
      } catch (err) {
        if (mounted) {
          setError(err instanceof Error ? err.message : t('PLAYER.FAILED_TO_LOAD_FILE'));
          setIsLoading(false);
        }
      }
    };

    fetchText();
    return () => {
      mounted = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t is stable per locale; refetch on URL change only
  }, [asset.url]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      logger.error('[TextDocumentViewer] Failed to copy');
    }
  };

  if (error) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_FILE')}</p>
        <p className="text-sm text-text-secondary">{error}</p>
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className={clsx('flex items-center justify-center h-full', 'bg-surface', className)}>
        <Loader2 className="w-8 h-8 animate-spin text-text-secondary" />
      </div>
    );
  }

  const pretty = kind === 'json' ? prettyJson(text, format) : null;
  const lineCount = text === '' ? 0 : text.split('\n').length;

  const buttonClass = clsx(
    'flex items-center gap-1 px-3 py-1.5 rounded-lg text-sm',
    'transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'hover:bg-overlay-light text-text-secondary'
  );

  return (
    <div
      className={clsx(
        'relative flex flex-col h-full',
        'rounded-b-xl overflow-hidden',
        'bg-surface',
        className
      )}
    >
      {/* Header */}
      <div
        className={clsx(
          'flex items-center justify-between px-4 py-2',
          'bg-surface border-b border-border'
        )}
      >
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm font-medium text-text truncate">{asset.name}</span>
          <span
            className={clsx(
              'px-2 py-0.5 text-xs rounded uppercase',
              'bg-overlay-light text-text-secondary'
            )}
          >
            {format}
          </span>
        </div>

        <div className="flex items-center gap-1">
          {kind === 'markdown' && (
            <button
              type="button"
              onClick={() => setShowRaw((prev) => !prev)}
              className={buttonClass}
              aria-pressed={showRaw}
              aria-label={showRaw ? t('PLAYER.TEXT_VIEW_RENDERED') : t('PLAYER.TEXT_VIEW_RAW')}
            >
              {showRaw ? (
                <>
                  <Eye className="w-4 h-4" />
                  {t('PLAYER.TEXT_VIEW_RENDERED')}
                </>
              ) : (
                <>
                  <FileCode className="w-4 h-4" />
                  {t('PLAYER.TEXT_VIEW_RAW')}
                </>
              )}
            </button>
          )}
          <button
            type="button"
            onClick={handleCopy}
            className={buttonClass}
            aria-label={copied ? t('PLAYER.COPIED') : t('PLAYER.COPY')}
          >
            {copied ? (
              <>
                <Check className="w-4 h-4 text-success" />
                {t('PLAYER.COPIED')}
              </>
            ) : (
              <>
                <Copy className="w-4 h-4" />
                {t('PLAYER.COPY')}
              </>
            )}
          </button>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-auto">
        {kind === 'markdown' && !showRaw ? (
          <MarkdownView text={text} />
        ) : kind === 'csv' ? (
          <CsvTable text={text} />
        ) : kind === 'json' && pretty !== null ? (
          <PlainLines text={pretty} />
        ) : (
          <PlainLines text={text} />
        )}
      </div>

      {/* Footer */}
      <div
        className={clsx(
          'flex items-center justify-between px-4 py-2 text-xs',
          'bg-surface border-t border-border text-text-secondary'
        )}
      >
        <span>{t('PLAYER.LINES_COUNT', { count: lineCount })}</span>
        <span>{t('PLAYER.CHARS_COUNT', { count: text.length })}</span>
      </div>
    </div>
  );
}
