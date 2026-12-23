/**
 * The shell's chrome around a screen: the top bar, the tenant banner (once, here) and the area
 * below them. Every frame (a Space's, Console's, the shell bar alone) is this chrome with its
 * own content in the area, so the bar and the banner look the same everywhere and show once.
 *
 * `contained` makes the area the containing block of fixed-position children. Console's
 * sidebar, panels and dock are `fixed`; contained, they sit below the bar instead of under it.
 */
import { useEffect, useRef, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { TopBarSlotProvider } from '@/shared/components/ui/primitives';
import { TenantContextBanner } from '@/features/tenants/components/TenantContextBanner';
import { OpenInHost } from './OpenInHost';
import { ShellTopBar } from './ShellTopBar';

/** Name of the CSS variable that holds the height of the bar and the banner above the area. */
export const SHELL_TOP_VAR = '--shell-top';

/**
 * Publishes the height of what sits above the area (the bar and, when shown, the tenant banner)
 * as `--shell-top` on the document. Panels that are fixed to the viewport (the Bin, the chat and
 * notification panels, the side panel) start below it, so a banner never sits under a panel.
 * Where nothing publishes it they use 48px, the bar alone.
 */
function usePublishShellTop(ref: React.RefObject<HTMLElement | null>) {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const root = document.documentElement;
    const publish = () =>
      root.style.setProperty(SHELL_TOP_VAR, `${el.getBoundingClientRect().height}px`);
    publish();
    if (typeof ResizeObserver === 'undefined')
      return () => root.style.removeProperty(SHELL_TOP_VAR);
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      root.style.removeProperty(SHELL_TOP_VAR);
    };
  }, [ref]);
}

export function ShellChrome({
  testId,
  contained = false,
  children,
}: {
  testId: string;
  contained?: boolean;
  children: ReactNode;
}) {
  const top = useRef<HTMLDivElement>(null);
  usePublishShellTop(top);
  return (
    <TopBarSlotProvider>
      <OpenInHost />
      <div className="relative z-10 flex h-screen w-full min-w-0 flex-col" data-testid={testId}>
        <div ref={top} className="shrink-0">
          <ShellTopBar />
          <TenantContextBanner />
        </div>
        <div
          className={clsx(
            'relative flex min-h-0 flex-1',
            contained ? '[contain:layout]' : 'flex-col'
          )}
        >
          {children}
        </div>
      </div>
    </TopBarSlotProvider>
  );
}
