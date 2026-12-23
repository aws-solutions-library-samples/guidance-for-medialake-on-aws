/**
 * MarkdownBody — render trusted-but-not-HTML markdown on brand.
 *
 * One renderer for every markdown surface (release notes, artifact READMEs, the
 * user guide) so styling cannot drift between them. GitHub-flavoured markdown
 * (tables, task lists, strikethrough) via remark-gfm; **no rehype-raw**, so HTML
 * in the source is shown as text rather than injected — safe by default.
 *
 * Links: relative `.md` links are handed to `onNavigate` (the Help feature
 * routes them); `app:` links deep-link into the product; everything else opens in
 * a new tab with `rel="noopener noreferrer"`.
 */
import type { AnchorHTMLAttributes, HTMLAttributes, ReactNode } from 'react';
import ReactMarkdown, { type Components, defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';

export interface MarkdownBodyProps {
  children: string;
  className?: string;
  /** Called for relative `.md`/`#anchor` links instead of following them. */
  onNavigate?: (href: string) => void;
  /** Called for `app:/route` links (in-product deep links). */
  onAppLink?: (route: string) => void;
  /** Slightly smaller type for embedded contexts (cards, panels). */
  compact?: boolean;
}

/**
 * The prose sheet every markdown surface shares: links, inline code, code blocks, tables,
 * lists, quotes and paragraphs. The chat thread uses it too (`features/chat/runtime/
 * MarkdownText.tsx`) and adds only its own heading sizes, table box and code header.
 */
export const MARKDOWN_PROSE =
  'text-[var(--color-text)] leading-relaxed ' +
  '[&_a]:text-[var(--color-primary)] [&_a]:underline ' +
  '[&_code]:rounded [&_code]:bg-[var(--color-surface-variant)] [&_code]:px-1 [&_code]:font-mono [&_code]:text-[0.9em] ' +
  '[&_pre]:overflow-x-auto [&_pre]:rounded [&_pre]:bg-[var(--color-surface-variant)] [&_pre]:p-3 [&_pre_code]:bg-transparent [&_pre_code]:p-0 ' +
  '[&_table]:my-3 [&_table]:w-full [&_table]:border-collapse ' +
  '[&_td]:border [&_td]:border-[var(--color-border)] [&_td]:px-2 [&_td]:py-1 ' +
  '[&_th]:border [&_th]:border-[var(--color-border)] [&_th]:px-2 [&_th]:py-1 [&_th]:text-left [&_th]:font-semibold ' +
  '[&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5 [&_li]:my-0.5 ' +
  '[&_blockquote]:border-l-2 [&_blockquote]:border-[var(--color-border)] [&_blockquote]:pl-3 [&_blockquote]:text-[var(--color-text-secondary)] ' +
  '[&_p]:my-2 [&_hr]:my-6 [&_hr]:border-[var(--color-border)] [&_img]:max-w-full';

const BASE =
  MARKDOWN_PROSE +
  ' [&_h1]:mt-6 [&_h1]:mb-3 [&_h1]:text-2xl [&_h1]:font-semibold ' +
  '[&_h2]:mt-6 [&_h2]:mb-2 [&_h2]:text-xl [&_h2]:font-semibold ' +
  '[&_h3]:mt-4 [&_h3]:mb-2 [&_h3]:text-lg [&_h3]:font-semibold';

function isRelativeDoc(href: string): boolean {
  return !/^[a-z][a-z0-9+.-]*:/i.test(href) && !href.startsWith('//');
}

/**
 * react-markdown strips every URL whose scheme is not http(s)/mailto/etc. — the
 * right default, but it also erases our in-product `app:` links. Let those through
 * unchanged; everything else keeps the library's sanitising (javascript: → '').
 */
function urlTransform(url: string): string {
  return url.startsWith('app:') ? url : defaultUrlTransform(url);
}

/**
 * Heading id, GitHub-style: lowercase, punctuation dropped, spaces to hyphens.
 * Mirrors `_slug` in scripts/extlint/gates_guide.py, which checks that every
 * `#anchor` link in the guide names a heading — the two must agree or the gate
 * passes links the page cannot honour.
 */
export function headingSlug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[`*_]/g, '')
    .replace(/[^a-z0-9\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-');
}

function textOf(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node === 'object' && 'props' in node) {
    return textOf((node as { props: { children?: ReactNode } }).props.children);
  }
  return '';
}

type HeadingTag = 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6';

function heading(Tag: HeadingTag) {
  return function Heading({
    children,
    ...rest
  }: HTMLAttributes<HTMLHeadingElement> & { children?: ReactNode }) {
    return (
      <Tag id={headingSlug(textOf(children))} {...rest}>
        {children}
      </Tag>
    );
  };
}

const HEADINGS: Components = {
  h1: heading('h1'),
  h2: heading('h2'),
  h3: heading('h3'),
  h4: heading('h4'),
  h5: heading('h5'),
  h6: heading('h6'),
};

export function MarkdownBody({
  children,
  className,
  onNavigate,
  onAppLink,
  compact,
}: MarkdownBodyProps) {
  const components: Components = {
    ...HEADINGS,
    a: ({
      href,
      children: linkChildren,
      ...rest
    }: AnchorHTMLAttributes<HTMLAnchorElement> & { children?: ReactNode }) => {
      const target = href ?? '';
      if (target.startsWith('app:') && onAppLink) {
        return (
          <a
            href={target.slice('app:'.length)}
            onClick={(e) => {
              e.preventDefault();
              onAppLink(target.slice('app:'.length));
            }}
            {...rest}
          >
            {linkChildren}
          </a>
        );
      }
      if (isRelativeDoc(target) && onNavigate) {
        return (
          <a
            href={target}
            onClick={(e) => {
              e.preventDefault();
              onNavigate(target);
            }}
            {...rest}
          >
            {linkChildren}
          </a>
        );
      }
      return (
        <a href={target} target="_blank" rel="noopener noreferrer" {...rest}>
          {linkChildren}
        </a>
      );
    },
  };
  return (
    <div className={[BASE, compact ? 'text-sm' : 'text-base', className ?? ''].join(' ')}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={components}
        urlTransform={urlTransform}
        skipHtml
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
