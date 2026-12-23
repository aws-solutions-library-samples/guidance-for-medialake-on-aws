/**
 * MarkdownText — themed assistant markdown renderer for the AG-UI thread.
 *
 * Wraps @assistant-ui/react-markdown's MarkdownTextPrimitive with remark-gfm. The prose
 * sheet is the app's one (`MARKDOWN_PROSE`, shared with MarkdownBody); this file adds only
 * what a chat reply needs on top: smaller headings, a table in a scroll box with a sticky
 * header row, and a code block with a language label and a Copy button.
 */
import { useEffect, useRef, useState, type ComponentPropsWithoutRef } from 'react';
import { MarkdownTextPrimitive } from '@assistant-ui/react-markdown';
import remarkGfm from 'remark-gfm';
import type { TextMessagePartComponent } from '@assistant-ui/react';
import { Check, Copy } from 'lucide-react';

import { useI18n } from '@/i18n';
import { MARKDOWN_PROSE } from '@/shared/components/ui/markdown';

const PROSE =
  `aui-md text-sm ${MARKDOWN_PROSE} ` +
  '[&_h1]:mt-5 [&_h1]:mb-2 [&_h1]:text-lg [&_h1]:font-semibold ' +
  '[&_h2]:mt-4 [&_h2]:mb-2 [&_h2]:text-base [&_h2]:font-semibold ' +
  '[&_h3]:mt-3 [&_h3]:mb-1 [&_h3]:text-sm [&_h3]:font-semibold ' +
  '[&>:first-child]:mt-0 [&>:last-child]:mb-0 ' +
  '[&_[data-code-header]+pre]:mt-0 [&_[data-code-header]+pre]:rounded-t-none';

/** A table in its own scroll box; the header row stays while the rows scroll. */
function Table(props: ComponentPropsWithoutRef<'table'> & { node?: unknown }) {
  const { node, ...rest } = props;
  void node;
  return (
    <div
      data-table-scroll=""
      className="my-3 max-h-[26rem] overflow-auto rounded-md border border-[var(--color-border)] [&_table]:my-0! [&_th]:sticky [&_th]:top-0 [&_th]:bg-[var(--surface-raised-bg)]"
    >
      <table {...rest} />
    </div>
  );
}

/** Language label and Copy, above a fenced code block. */
export function CodeHeader({ language, code }: { language: string | undefined; code: string }) {
  const { t } = useI18n(['chat']);
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
    } catch {
      return;
    }
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div
      data-code-header=""
      className="mt-3 flex items-center justify-between rounded-t-md bg-[var(--color-surface-variant)] px-3 py-1 text-xs text-[var(--color-text-tertiary)]"
    >
      <span>{language || t('chat:CODE.PLAIN', { defaultValue: 'text' })}</span>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label={
          copied
            ? t('chat:CODE.COPIED', { defaultValue: 'Copied' })
            : t('chat:CODE.COPY_CODE', { defaultValue: 'Copy code' })
        }
        className="inline-flex items-center gap-1 rounded px-1 hover:text-[var(--color-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-primary)]"
      >
        {copied ? (
          <Check aria-hidden="true" className="h-3 w-3" />
        ) : (
          <Copy aria-hidden="true" className="h-3 w-3" />
        )}
        {copied
          ? t('chat:CODE.COPIED', { defaultValue: 'Copied' })
          : t('chat:CODE.COPY', { defaultValue: 'Copy' })}
      </button>
    </div>
  );
}

const COMPONENTS = { table: Table, CodeHeader };

export const MarkdownText: TextMessagePartComponent = () => {
  return (
    <MarkdownTextPrimitive remarkPlugins={[remarkGfm]} components={COMPONENTS} className={PROSE} />
  );
};
