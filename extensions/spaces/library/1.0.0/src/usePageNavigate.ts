/**
 * The `navigate` the shared pages take: it rewrites the page's own address (its search and
 * history state) and nothing else. Console's route files pass the router's `useNavigate({ from })`;
 * here the page's address is the current one, under `/s/library/`.
 */
import { useCallback } from 'react';
import { useLocation, useRouter, type NavigateOptions } from '@tanstack/react-router';
import type { PageNavigate } from '@/shared/components/navigation/pageNavigate';

export function usePageNavigate<TSearch>(): PageNavigate<TSearch> {
  const router = useRouter();
  const pathname = useLocation({ select: (l) => l.pathname });
  return useCallback(
    (options) =>
      router.navigate({
        to: pathname,
        search: options.search ?? true,
        state: options.state,
        replace: options.replace,
      } as NavigateOptions),
    [router, pathname]
  );
}
