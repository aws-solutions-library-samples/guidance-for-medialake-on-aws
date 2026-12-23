/**
 * Routes that had no page of their own now redirect to the page that does the work:
 * /workflows lands on Pipelines and /settings/branding on the Appearance page's Branding tab.
 */
import { describe, expect, it } from 'vitest';
import { isRedirect } from '@tanstack/react-router';
import { Route as WorkflowsRoute } from '../workflows';
import { Route as BrandingRoute } from '../settings/branding';
import { Route as AppearanceRoute } from '../settings/appearance';

type BeforeLoad = (ctx: { location: { pathname: string } }) => unknown;

function thrownBy(beforeLoad: unknown, pathname: string): unknown {
  try {
    (beforeLoad as BeforeLoad)({ location: { pathname } });
  } catch (err) {
    return err;
  }
  return undefined;
}

describe('empty route redirects', () => {
  it.each(['/workflows', '/workflows/'])('%s redirects to Pipelines', (pathname) => {
    const err = thrownBy(WorkflowsRoute.options.beforeLoad, pathname);
    expect(isRedirect(err)).toBe(true);
    expect((err as { options: { to: string } }).options.to).toBe('/workflows/pipelines');
  });

  it('leaves the pages under /workflows alone', () => {
    expect(thrownBy(WorkflowsRoute.options.beforeLoad, '/workflows/pipelines')).toBeUndefined();
    expect(thrownBy(WorkflowsRoute.options.beforeLoad, '/workflows/ai-models')).toBeUndefined();
  });

  it('/settings/branding redirects to the Branding tab of Appearance', () => {
    const err = thrownBy(BrandingRoute.options.beforeLoad, '/settings/branding');
    expect(isRedirect(err)).toBe(true);
    const { to, search } = (err as { options: { to: string; search: unknown } }).options;
    expect(to).toBe('/settings/appearance');
    expect(search).toEqual({ tab: 'branding' });
  });

  it('Appearance reads only a known tab from the URL', () => {
    const validate = AppearanceRoute.options.validateSearch as (s: Record<string, unknown>) => {
      tab?: string;
    };
    expect(validate({ tab: 'branding' })).toEqual({ tab: 'branding' });
    expect(validate({ tab: 'themes' })).toEqual({ tab: 'themes' });
    expect(validate({ tab: 'nope' })).toEqual({ tab: undefined });
    expect(validate({})).toEqual({ tab: undefined });
  });
});
