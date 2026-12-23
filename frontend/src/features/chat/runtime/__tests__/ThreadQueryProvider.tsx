/**
 * Test harness: the thread's composer is the mention engine, which reads the mention
 * capabilities through React Query. Queries are disabled here, so no request leaves the test.
 */
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const client = new QueryClient({
  defaultOptions: { queries: { enabled: false, retry: false } },
});

export function ThreadQueryProvider({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
