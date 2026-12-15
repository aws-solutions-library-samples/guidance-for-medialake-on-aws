/**
 * Copy and download for a block of text — the pair every structured view wants
 * and each used to build for itself (or not offer at all).
 *
 * Both take the text LAZILY, as a function, so a view holding thousands of log
 * lines does not join them into one string on every render just to have it
 * ready for a button nobody may press.
 */

import { useEffect, useState } from 'react';
import { Check, Copy, Download } from 'lucide-react';
import { Button, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { downloadText } from './downloadText';

type TextSource = string | (() => string);

function resolve(source: TextSource): string {
  return typeof source === 'function' ? source() : source;
}

export interface CopyTextButtonProps {
  /** The text to copy, or a function producing it at click time. */
  text: TextSource;
  /** Visible label. Defaults to "Copy". */
  label?: string;
  /** Show only the icon; the label becomes the accessible name. */
  iconOnly?: boolean;
  'data-testid'?: string;
}

export function CopyTextButton({
  text,
  label,
  iconOnly = false,
  'data-testid': testId,
}: CopyTextButtonProps) {
  const { t } = useI18n('common');
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const id = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(id);
  }, [copied]);

  const name = label ?? t('ACTIONS.COPY');
  const Icon = copied ? Check : Copy;

  return (
    <Button
      variant={iconOnly ? 'ghost' : 'outline'}
      size="sm"
      aria-label={iconOnly ? name : undefined}
      data-testid={testId}
      onPress={() => {
        navigator.clipboard.writeText(resolve(text)).then(
          () => setCopied(true),
          (error: unknown) => {
            logger.error('[CopyTextButton] clipboard write failed', { error });
            toast.error(t('STRUCTURED.COPY_FAILED'));
          }
        );
      }}
    >
      <Icon size={14} aria-hidden="true" />
      {!iconOnly && (copied ? t('STATUS.COPIED') : name)}
    </Button>
  );
}

export interface DownloadTextButtonProps {
  /** The text to save, or a function producing it at click time. */
  text: TextSource;
  /** File name offered to the browser, extension included. */
  filename: string;
  /** MIME type of the saved file. */
  mimeType?: string;
  label?: string;
  'data-testid'?: string;
}

export function DownloadTextButton({
  text,
  filename,
  mimeType,
  label,
  'data-testid': testId,
}: DownloadTextButtonProps) {
  const { t } = useI18n('common');
  return (
    <Button
      variant="outline"
      size="sm"
      data-testid={testId}
      onPress={() => downloadText(filename, resolve(text), mimeType)}
    >
      <Download size={14} aria-hidden="true" />
      {label ?? t('ACTIONS.DOWNLOAD')}
    </Button>
  );
}
