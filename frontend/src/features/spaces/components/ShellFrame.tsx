/**
 * The shell-bar-alone frame: the shell top bar and the tenant banner, then the page, with no
 * Space's sidebar. For the root pages that belong to the shell and stay open to every signed-in
 * user (`/spaces`, `/me`, `/help`, `/chat/<id>`, ...), and for the screens that say a user
 * cannot go further ("no access", "no Spaces assigned").
 *
 * `children` replaces the router outlet for those screens.
 */
import type { ReactNode } from 'react';
import { Outlet } from '@tanstack/react-router';
import { ShellChrome } from './ShellChrome';

export function ShellFrame({ children }: { children?: ReactNode }) {
  return (
    <ShellChrome testId="shell-frame">
      <main
        id="main-content"
        tabIndex={-1}
        className="relative flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4 scrollbar-thin"
      >
        {children ?? <Outlet />}
      </main>
    </ShellChrome>
  );
}
