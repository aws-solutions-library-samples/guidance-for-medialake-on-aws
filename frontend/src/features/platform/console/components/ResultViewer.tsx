/**
 * ResultViewer — renders a console/preset execution result.
 *
 * Shows an outcome badge, status code, timing, and a formatted (JSON) payload
 * with copy-to-clipboard. Size-aware: large payloads are already truncated by
 * the backend.
 */

import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { Check, Copy } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Spinner } from '@/shared/components/ui/primitives';
import type { ConsoleResult } from '../types';

interface ResultViewerProps {
  result?: ConsoleResult | null;
  isLoading?: boolean;
  error?: Error | null;
}

function extractPayload(result: ConsoleResult): unknown {
  if (result.error) return { error: result.error };
  if (result.response !== undefined) return result.response;
  if (result.result !== undefined) return result.result;
  return result;
}

function stringify(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function ResultViewer({ result, isLoading, error }: ResultViewerProps) {
  const { t } = useI18n('settings');
  const [copied, setCopied] = useState(false);

  const text = result ? stringify(extractPayload(result)) : '';

  const handleCopy = useCallback(() => {
    if (!text) return;
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [text]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-10">
        <Spinner size="md" label={t('SERVICE_CONSOLE.RESULT.TITLE')} />
      </div>
    );
  }

  if (error) {
    return <div className="py-6 text-center text-sm text-danger">{error.message}</div>;
  }

  if (!result) {
    return (
      <div className="py-8 text-center text-sm text-text-secondary">
        {t('SERVICE_CONSOLE.RESULT.EMPTY')}
      </div>
    );
  }

  const ok = result.ok !== false && !result.error;
  const statusCode = result.status ?? result.statusCode ?? null;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={ok ? 'success' : 'danger'}>
          {ok ? t('SERVICE_CONSOLE.RESULT.OK') : t('SERVICE_CONSOLE.RESULT.ERROR')}
        </Badge>
        {statusCode !== null && (
          <span className="text-xs text-text-secondary">
            {t('SERVICE_CONSOLE.RESULT.STATUS')}: {statusCode}
          </span>
        )}
        {typeof result.tookMs === 'number' && (
          <span className="text-xs text-text-secondary">
            {t('SERVICE_CONSOLE.RESULT.TOOK', { ms: result.tookMs })}
          </span>
        )}
        {result.truncated && (
          <Badge variant="warning">{t('SERVICE_CONSOLE.RESULT.TRUNCATED')}</Badge>
        )}
        <span className="flex-1" />
        <Button variant="outline" size="sm" onPress={handleCopy} isDisabled={!text}>
          {copied ? <Check className="mr-1 h-3.5 w-3.5" /> : <Copy className="mr-1 h-3.5 w-3.5" />}
          {copied ? t('SERVICE_CONSOLE.RESULT.COPIED') : t('SERVICE_CONSOLE.RESULT.COPY')}
        </Button>
      </div>
      <pre
        className={clsx(
          'max-h-[420px] overflow-auto rounded-lg p-3 text-xs leading-relaxed',
          'border border-surface-border bg-surface-variant',
          'font-mono whitespace-pre-wrap break-words text-text'
        )}
      >
        {text}
      </pre>
    </div>
  );
}
