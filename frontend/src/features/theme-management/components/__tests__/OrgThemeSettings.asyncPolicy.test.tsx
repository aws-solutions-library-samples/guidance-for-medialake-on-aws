/**
 * OrgThemeSettings async policy initialization.
 *
 * On direct navigation the settings form mounts while both the app-shell
 * theme-runtime request and the admin policy query are still in flight. The old
 * component initialized local fields from defaults once and never re-seeded
 * them, so the page displayed defaults and Save could overwrite the real org
 * policy that arrived a moment later.
 */

import { render, screen } from '@testing-library/react';
import * as React from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import type { OrgThemePolicy } from '@/config/theme-types';

const state = vi.hoisted(() => ({
  policy: undefined as OrgThemePolicy | undefined,
  adminThemeListCalls: 0,
}));
const mutation = vi.hoisted(() => ({ mutate: vi.fn(), isPending: false }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/stores/themeStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/stores/themeStore')>();
  return {
    ...actual,
    useAdminThemes: () => [],
    useOrgThemePolicy: () => null,
    useThemeActions: () => ({
      setAdminThemes: vi.fn(),
      setOrgThemePolicy: vi.fn(),
      setDefaultTheme: vi.fn(),
    }),
  };
});
vi.mock('../../api', () => ({
  useAdminThemesList: () => {
    // A mount effect runs once per subscribing component instance, so a form
    // remount (a fresh query observer) increments this; a rerender does not.
    React.useEffect(() => {
      state.adminThemeListCalls += 1;
    }, []);
    return { data: [] };
  },
  useOrgThemePolicyQuery: () => ({ data: state.policy }),
  useDeleteAdminTheme: () => mutation,
  useUpdateAdminTheme: () => mutation,
  useUpdateOrgThemePolicy: () => mutation,
  useSetDefaultAdminTheme: () => mutation,
}));
vi.mock('../AdminThemeList', () => ({ AdminThemeList: () => null }));
vi.mock('../TenantBrandingEditor', () => ({ TenantBrandingEditor: () => null }));
vi.mock('@/shared/components/ui/primitives', () => {
  const Surface = ({ children }: { children?: ReactNode }) => <div>{children}</div>;
  Surface.Header = Surface;
  Surface.Body = Surface;
  Surface.Footer = Surface;
  return {
    Surface,
    Button: ({ children }: { children?: ReactNode }) => <button>{children}</button>,
    Select: ({ label, selectedKey }: { label: string; selectedKey?: React.Key | null }) => (
      <output data-testid={`select-${label}`}>{String(selectedKey ?? '')}</output>
    ),
    SelectItem: ({ children }: { children?: ReactNode }) => <>{children}</>,
    Switch: ({
      'aria-label': label,
      isSelected,
    }: {
      'aria-label'?: string;
      isSelected?: boolean;
    }) => <output data-testid={`switch-${label}`}>{String(isSelected)}</output>,
    Checkbox: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
    Input: ({ value }: { value?: string }) => <input value={value} readOnly />,
    Separator: () => <hr />,
  };
});

import { OrgThemeSettings } from '../OrgThemeSettings';

const policy: OrgThemePolicy = {
  tenantId: 'tenant-1',
  defaultThemeId: 'minimal',
  defaultColorMode: 'light',
  defaultReduceEffects: true,
  lockedPrimaryColor: '#123456',
  hiddenBuiltInThemes: ['aurora'],
  branding: {
    faviconUrl: null,
    smallLogoUrl: null,
    fullLogoUrl: null,
    logoAltText: 'Example logo',
    orgDisplayName: 'Example News',
  },
};

describe('OrgThemeSettings policy initialization', () => {
  it('re-seeds local form fields when the authoritative policy arrives after mount', () => {
    state.policy = undefined;
    const view = render(<OrgThemeSettings section="themes" />);
    expect(screen.getByTestId('select-ORG_THEME_SETTINGS.DEFAULT_THEME_LABEL')).toHaveTextContent(
      'aurora'
    );
    expect(
      screen.getByTestId('select-ORG_THEME_SETTINGS.DEFAULT_COLOR_MODE_LABEL')
    ).toHaveTextContent('dark');

    state.policy = policy;
    view.rerender(<OrgThemeSettings section="themes" />);

    expect(screen.getByTestId('select-ORG_THEME_SETTINGS.DEFAULT_THEME_LABEL')).toHaveTextContent(
      'minimal'
    );
    expect(
      screen.getByTestId('select-ORG_THEME_SETTINGS.DEFAULT_COLOR_MODE_LABEL')
    ).toHaveTextContent('light');
    expect(
      screen.getByTestId('switch-ORG_THEME_SETTINGS.DEFAULT_REDUCE_EFFECTS_LABEL')
    ).toHaveTextContent('true');
    expect(screen.getAllByDisplayValue('#123456')).toHaveLength(2);
  });

  it('never asks for config/themes, which no backend serves', () => {
    // GET config/themes answered 403 on every Appearance load: the themes CRUD has not
    // been built, and the authorizer denies unmapped routes. Org themes come from the
    // theme-runtime the app shell already loads into the store.
    state.policy = policy;
    state.adminThemeListCalls = 0;
    render(<OrgThemeSettings section="themes" />);
    expect(state.adminThemeListCalls).toBe(0);
    // Its publish / delete / edit actions would call the same missing endpoint.
    expect(screen.queryByText('ORG_THEME_SETTINGS.SECTION_ORG_THEMES')).toBeNull();
  });
});
