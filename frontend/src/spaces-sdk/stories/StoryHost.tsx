/**
 * What an SDK export needs around it in Storybook: a query cache, a router, and an API that
 * answers from fixtures. In the application the shell supplies all three; a story has no
 * live API, so `StoryHost` answers requests from the `responses` it is given.
 *
 * A response is matched on `METHOD path` (a regular expression over, for example,
 * `GET /v1/assets/a-1`) and wrapped as `{ status: 'success', data }`.
 */
import { useEffect, useState, createContext, useContext, type ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';
import { installMockApi, type MockResponse } from './mockApi';

const ChildrenContext = createContext<ReactNode>(null);
function Slot() {
  return <>{useContext(ChildrenContext)}</>;
}

export function StoryHost({
  responses = [],
  children,
}: {
  responses?: MockResponse[];
  children: ReactNode;
}) {
  // Installed while rendering, so the first request a child makes already finds the fixtures.
  // Stories are not rendered in StrictMode, where a second mount would find them removed.
  const [uninstall] = useState(() => installMockApi(responses));
  const [client] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  );
  const [router] = useState(() =>
    createRouter({
      routeTree: createRootRoute({ component: Slot }),
      history: createMemoryHistory({ initialEntries: ['/'] }),
    })
  );

  useEffect(
    () => () => {
      uninstall();
      client.clear();
    },
    [uninstall, client]
  );

  return (
    <QueryClientProvider client={client}>
      <ChildrenContext.Provider value={children}>
        <RouterProvider router={router} />
      </ChildrenContext.Provider>
    </QueryClientProvider>
  );
}
