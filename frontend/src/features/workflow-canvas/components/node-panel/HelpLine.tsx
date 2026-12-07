/**
 * HelpLine — a parameter's help, on up to two lines while it fits.
 *
 * Collapsed, it shows as much as two lines hold and ends in an ellipsis only when the
 * text really is cut (a written `help` is one line by the G24 cap; a description used
 * in its place is a paragraph, and two lines show most of them whole). More appears when the line is cut or when there is a
 * longer description behind a short `help`; it opens the whole text, wrapped. The cut
 * is measured, not counted: a cap in characters cut text that would have fitted.
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@/shared/components/ui/primitives';

export interface HelpLineProps {
  /** Shown on the line: the manifest's `help`, else the whole description. */
  text: string;
  /** Shown when opened; defaults to `text`. */
  fullText?: string;
  /** Text before the help, on the same line (for example "Required when …."). */
  prefix?: ReactNode;
  moreLabel: string;
  lessLabel: string;
}

export function HelpLine({ text, fullText, prefix, moreLabel, lessLabel }: HelpLineProps) {
  const lineRef = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [cut, setCut] = useState(false);
  const full = fullText && fullText.length > 0 ? fullText : text;
  const hasLonger = full !== text;

  useLayoutEffect(() => {
    const el = lineRef.current;
    if (!el || open) return;
    // jsdom reports zero widths: no layout reads as "not cut".
    const measure = () => setCut(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [open, text]);

  const toggle = (cut || hasLonger || open) && (
    <Button
      variant="ghost"
      size="sm"
      className="h-auto shrink-0 px-1 py-0 text-xs"
      aria-expanded={open}
      onPress={() => setOpen((v) => !v)}
    >
      {open ? lessLabel : moreLabel}
    </Button>
  );

  if (open) {
    return (
      <span className="block">
        {prefix}
        {full}
        {toggle}
      </span>
    );
  }
  return (
    <span className="flex min-w-0 items-end">
      <span ref={lineRef} className="line-clamp-2 min-w-0 flex-1">
        {prefix}
        {text}
      </span>
      {toggle}
    </span>
  );
}
