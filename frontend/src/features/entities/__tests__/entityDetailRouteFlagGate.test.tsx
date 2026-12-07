/**
 * The entity detail route is unconditional (was: a tenant flag gate).
 *
 * Renders the REAL route component — `createFileRoute` is stubbed so `.component`
 * is reachable, following the `features/auth/__tests__/loginFederationSurface`
 * precedent.
 *
 * The three rows this file used to pin (flag ON → renderer, OFF → legacy screen,
 * UNRESOLVED → neither) are gone with the gate. What replaces them is the reason
 * the gate was removed: `featureFlags.entityViews` defaults to `false`, so a
 * deployment with the feature installed and resolving correctly still served the
 * legacy screen. Two of these tests are therefore regression locks — the route
 * must render the renderer with no tenant read at all, and must not gain a
 * pending shell that a flag reintroduction would need.
 *
 * Choosing the fallback is `EntityViewRoute`'s job, one rung down: it mounts the
 * Generic Fallback View when resolution reports `rung === 'fallback'`.
 * `LegacyEntityDetail` is still exported from `features/entities` for that
 * caller, which is why it is still mocked here — the point of
 * the second test is that the ROUTE never reaches for it.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseFeatureFlag = vi.fn();
const mockGuardProps = vi.fn();

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({
    ...options,
    useParams: () => ({ entityId: 'ent-1' }),
    // The Provenance & activity panel's URL state (`?panel=&activity=`).
    useSearch: () => ({}),
    fullPath: '/metadata/entities/$entityId',
  }),
  // RequirePermission redirects on denial, so the route now pulls this in.
  useNavigate: () => vi.fn(),
}));

// Passthrough guard that records what it was asked to enforce. Recording the props is
// the point: the route must gate on the subject it SHOWS. It used to inherit a
// subtree-wide `read`/`Setting` gate from the /metadata layout, which denied entities
// to any read-only role while the API served them the entity with HTTP 200.
vi.mock('@/authorization', () => ({
  RequirePermission: ({ children, ...rest }: { children: React.ReactNode }) => {
    mockGuardProps(rest);
    return <>{children}</>;
  },
}));

vi.mock('@/features/entities', () => ({
  EntityViewRoute: ({ entityId }: { entityId: string }) => (
    <div data-testid="renderer">{entityId}</div>
  ),
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy">{entityId}</div>
  ),
}));

// Inert unless someone reintroduces a flag read — which is exactly what makes the
// third test an assertion rather than a tautology. The route's only imports are
// mocked above, so the real config barrel never loads either way.
vi.mock('@/features/config', () => ({
  useFeatureFlag: (flag: string) => mockUseFeatureFlag(flag),
}));

import { Route } from '@/routes/_layout/metadata/entities.$entityId';

const RouteComponent = (Route as unknown as { component: () => React.ReactElement }).component;

beforeEach(() => {
  vi.clearAllMocks();
});

describe('entity detail route — unconditional renderer', () => {
  it('renders the view renderer with the route entityId', () => {
    render(<RouteComponent />);
    expect(screen.getByTestId('renderer')).toHaveTextContent('ent-1');
  });

  it('gates on read/Entity — the subject it renders, not the layout’s Setting', () => {
    render(<RouteComponent />);
    expect(mockGuardProps).toHaveBeenCalledWith(
      expect.objectContaining({ action: 'read', subject: 'Entity' })
    );
  });

  it('never renders the fallback screen directly — that is the renderer’s call', () => {
    render(<RouteComponent />);
    expect(screen.queryByTestId('legacy')).not.toBeInTheDocument();
  });

  it('reads NO feature flag (regression lock on the retired entityViews gate)', () => {
    render(<RouteComponent />);
    expect(mockUseFeatureFlag).not.toHaveBeenCalled();
  });

  it('renders the renderer immediately, with no pending shell', () => {
    render(<RouteComponent />);
    // The gate held this window open while the tenant detail loaded. Nothing
    // gates the route now, so there is no shell and nothing to swap.
    expect(screen.queryByTestId('entity-detail-flag-pending')).not.toBeInTheDocument();
    expect(screen.getByTestId('renderer')).toBeInTheDocument();
  });
});
