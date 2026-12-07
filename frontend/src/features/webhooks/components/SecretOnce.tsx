/**
 * SecretOnce — a value the server returns exactly once (a generated signing secret).
 *
 * Shown in a warning block with a copy control. Never persisted: the parent drops it
 * when dismissed, and the query cache never holds it.
 */

import { useState } from 'react';
import { AlertTriangle, Check, Copy } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button } from '@/shared/components/ui/primitives';

interface SecretOnceProps {
  label: string;
  value: string;
  onDismiss?: () => void;
}

export function SecretOnce({ label, value, onDismiss }: SecretOnceProps) {
  const { t } = useI18n(['settings', 'common']);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (error) {
      logger.error('[SecretOnce] copy failed', { error });
    }
  };

  return (
    <div
      role="alert"
      className="rounded-lg border border-status-warning-text/40 bg-status-warning-bg p-3"
    >
      <div className="flex items-start gap-2">
        <AlertTriangle
          className="mt-0.5 h-4 w-4 shrink-0 text-status-warning-text"
          aria-hidden="true"
        />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-status-warning-text">
            {t('WEBHOOKS.SECRET.TITLE', { ref: label })}
          </p>
          <p className="mt-0.5 text-xs text-status-warning-text/90">
            {t('WEBHOOKS.SECRET.WARNING')}
          </p>
        </div>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto rounded-md border border-border bg-surface px-2 py-1 font-mono text-xs text-text">
          {value}
        </code>
        <Button variant="secondary" size="sm" onPress={copy} aria-label={t('WEBHOOKS.SECRET.COPY')}>
          {copied ? (
            <Check className="h-4 w-4" aria-hidden="true" />
          ) : (
            <Copy className="h-4 w-4" aria-hidden="true" />
          )}
        </Button>
        {onDismiss && (
          <Button variant="ghost" size="sm" onPress={onDismiss}>
            {t('WEBHOOKS.SECRET.DONE')}
          </Button>
        )}
      </div>
    </div>
  );
}
