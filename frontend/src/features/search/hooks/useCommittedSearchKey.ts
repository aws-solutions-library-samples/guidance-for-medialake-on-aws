/**
 * A key that changes when the search address was REPLACED rather than refined.
 *
 * The search box keeps a reader's draft across ordinary address changes — ticking a facet,
 * changing the sort or the scope must not overwrite what they are typing.
 * Two kinds of navigation are different: browser back/forward, and an explicit
 * replay of a history entry or saved search. Both put a DIFFERENT search on screen, and the
 * box must then show that search's text even if the reader had typed something.
 *
 * Replays mark themselves by navigating with `state: { searchReplay: true }`; traversal is read
 * from the history action. Everything else leaves the key unchanged.
 */
import { useEffect, useState } from 'react';
import { useRouter, useRouterState } from '@tanstack/react-router';
import type { SearchTransitionKind } from '../api/telemetry';

export function useCommittedSearchKey(): string {
  const router = useRouter();
  const [generation, setGeneration] = useState(0);
  useEffect(
    () =>
      router.history.subscribe(({ action, location }) => {
        const traversal =
          action.type === 'BACK' || action.type === 'FORWARD' || action.type === 'GO';
        const replay = (location.state as { searchReplay?: unknown } | undefined)?.searchReplay;
        if (traversal || replay === true) setGeneration((n) => n + 1);
      }),
    [router]
  );
  return String(generation);
}

/**
 * How the current search address was reached, for telemetry.
 *
 * Entry points tag their navigation with `state.searchTransition` (see `withTransition`);
 * a history replay tags `searchReplay`, and back/forward is read from the history action. An
 * untagged change on the route is a refinement — a facet, the sort, the scope.
 */
export function useSearchTransitionOrigin(): SearchTransitionKind {
  const router = useRouter();
  const location = useRouterState({ select: (s) => s.location });
  const [traversed, setTraversed] = useState(false);
  useEffect(
    () =>
      router.history.subscribe(({ action }) => {
        setTraversed(action.type === 'BACK' || action.type === 'FORWARD' || action.type === 'GO');
      }),
    [router]
  );
  const state = location.state as { searchTransition?: unknown; searchReplay?: unknown };
  if (traversed || state.searchReplay === true) return 'replay';
  const tagged = state.searchTransition;
  return tagged === 'new' || tagged === 'edit' || tagged === 'profile-change' ? tagged : 'refine';
}
