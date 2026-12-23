/** Binds `openIn` to the router, the user's claims and the registry while the shell is mounted. */
import { useContext, useEffect } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { useRouter } from '@tanstack/react-router';
import { UserContext } from '@/authorization';
import { bindOpenIn } from '../openIn';
import { spaceRegistry } from '../registry';

export function OpenInHost() {
  // Outside the app (an isolated frame in a test) there may be no router or query client: bind nothing.
  const router = useRouter({ warn: false });
  const queryClient = useContext(QueryClientContext);
  const scopes = useContext(UserContext)?.scopes;
  useEffect(
    () =>
      !router || !queryClient
        ? undefined
        : bindOpenIn({
            navigate: (href) => void router.navigate({ href }),
            scopes,
            registry: spaceRegistry,
            queryClient,
          }),
    [router, queryClient, scopes]
  );
  return null;
}
