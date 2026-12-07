/**
 * CopyReferenceButton — copies a `{{nodes.<alias>.output.<path>}}` reference, so
 * it can be pasted into any other node's field.
 *
 * A sibling of whatever row it sits in, never nested inside another button, and it
 * stops propagation: in the reference picker the row itself INSERTS, and copying
 * must not also insert.
 */

import { useEffect, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { clsx } from 'clsx';
import { Tooltip, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export function CopyReferenceButton({
  reference,
  className,
}: {
  reference: string;
  className?: string;
}) {
  const { t } = useI18n('workflows');
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const id = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(id);
  }, [copied]);

  const Icon = copied ? Check : Copy;
  return (
    <Tooltip content={copied ? t('CANVAS.REFERENCE_COPIED') : reference}>
      <button
        type="button"
        aria-label={t('CANVAS.COPY_REFERENCE', { reference })}
        onClick={(e) => {
          e.stopPropagation();
          e.preventDefault();
          navigator.clipboard.writeText(reference).then(
            () => setCopied(true),
            () => toast.error(t('CANVAS.REFERENCE_COPY_FAILED'))
          );
        }}
        className={clsx(
          'nodrag inline-flex h-5 w-5 flex-shrink-0 items-center justify-center rounded text-text-tertiary',
          'hover:bg-[var(--surface-bg-hover)] hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
          copied && 'text-wf-status-success',
          className
        )}
      >
        <Icon className="h-3 w-3" aria-hidden />
      </button>
    </Tooltip>
  );
}
