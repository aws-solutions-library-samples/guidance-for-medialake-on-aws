/**
 * MarkdownText — themed assistant markdown renderer for the AG-UI thread.
 *
 * Wraps @assistant-ui/react-markdown's MarkdownTextPrimitive (a
 * TextMessagePartComponent) with remark-gfm and Media Lake styling, so tables,
 * lists, links, and code render on-brand. Used as the `Text` part component in
 * the AssistantThread's assistant message.
 */
import { MarkdownTextPrimitive } from '@assistant-ui/react-markdown';
import remarkGfm from 'remark-gfm';
import type { TextMessagePartComponent } from '@assistant-ui/react';

export const MarkdownText: TextMessagePartComponent = () => {
  return (
    <MarkdownTextPrimitive
      remarkPlugins={[remarkGfm]}
      className="aui-md text-sm leading-relaxed text-[var(--color-text)] [&_a]:text-[var(--color-primary)] [&_a]:underline [&_code]:rounded [&_code]:bg-[var(--color-surface-variant)] [&_code]:px-1 [&_pre]:overflow-x-auto [&_pre]:rounded [&_pre]:bg-[var(--color-surface-variant)] [&_pre]:p-2 [&_table]:my-2 [&_table]:w-full [&_table]:border-collapse [&_td]:border [&_td]:border-[var(--color-border)] [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-[var(--color-border)] [&_th]:px-2 [&_th]:py-1 [&_th]:text-left [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_blockquote]:border-l-2 [&_blockquote]:border-[var(--color-border)] [&_blockquote]:pl-3"
    />
  );
};
