/**
 * In-app links navigate without a reload; in-page Back returns to where the reader was.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { InAppLink } from '../InAppLink';
import { useNavigateBack } from '../useNavigateBack';

function BackButton() {
  const back = useNavigateBack({ to: '/list' } as never);
  return (
    <button type="button" onClick={back}>
      back
    </button>
  );
}

function buildRouter(initial: string) {
  const root = createRootRoute({ component: () => <Outlet /> });
  const list = createRoute({
    getParentRoute: () => root,
    path: '/list',
    component: () => <div data-testid="list" />,
  });
  const origin = createRoute({
    getParentRoute: () => root,
    path: '/origin',
    validateSearch: (s: Record<string, unknown>) => ({ q: s.q as string | undefined }),
    component: () => (
      <div data-testid="origin">
        <InAppLink href="/detail">open</InAppLink>
      </div>
    ),
  });
  const detail = createRoute({
    getParentRoute: () => root,
    path: '/detail',
    component: () => (
      <div data-testid="detail">
        <BackButton />
      </div>
    ),
  });
  return createRouter({
    routeTree: root.addChildren([list, origin, detail]),
    history: createMemoryHistory({ initialEntries: [initial] }),
  });
}

afterEach(() => cleanup());

describe('InAppLink', () => {
  it('navigates in place on a plain click', async () => {
    const router = buildRouter('/origin');
    render(<RouterProvider router={router} />);
    const link = await screen.findByText('open');
    expect(link.getAttribute('href')).toBe('/detail');
    expect(fireEvent.click(link, { button: 0 })).toBe(false);
    await screen.findByTestId('detail');
  });

  it('leaves a modified click to the browser', async () => {
    const router = buildRouter('/origin');
    render(<RouterProvider router={router} />);
    expect(fireEvent.click(await screen.findByText('open'), { button: 0, ctrlKey: true })).toBe(
      true
    );
    expect(router.state.location.pathname).toBe('/origin');
  });

  it('is a plain anchor outside a router', () => {
    render(<InAppLink href="/detail">open</InAppLink>);
    expect(fireEvent.click(screen.getByText('open'), { button: 0 })).toBe(true);
  });
});

describe('useNavigateBack', () => {
  it('returns to the page the reader came from, with its state', async () => {
    const router = buildRouter('/origin?q=x');
    render(<RouterProvider router={router} />);
    fireEvent.click(await screen.findByText('open'));
    fireEvent.click(await screen.findByText('back'));
    await screen.findByTestId('origin');
    expect(router.state.location.search).toEqual({ q: 'x' });
  });

  it('falls back on a cold open', async () => {
    const router = buildRouter('/detail');
    render(<RouterProvider router={router} />);
    await act(async () => {
      fireEvent.click(await screen.findByText('back'));
    });
    await screen.findByTestId('list');
  });
});
