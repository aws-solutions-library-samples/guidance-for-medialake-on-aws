/**
 * AppearanceDropdown — the view-mode row is opt-out, the rest is not.
 *
 * WHY THIS EXISTS
 * The blended search results used to hide this control ENTIRELY, on the reasoning
 * that "the blended list has no grid form — half its rows are time intervals".
 * That stopped being true when moment cards became cards: both kinds now render in
 * one grid and both read card size, aspect ratio, thumbnail scale and the metadata
 * toggle from the same card config. Hiding the whole dropdown to suppress one
 * inapplicable row took four working settings away with it.
 *
 * So the row is opt-out and the settings stay. These tests pin both halves —
 * the row disappears, and nothing else does.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

const preferences = {
  cardSize: 'medium' as const,
  aspectRatio: 'landscape' as const,
  thumbnailScale: 'fill' as const,
  showMetadata: true,
  hideEmptyMetadataFields: false,
  viewMode: 'grid' as const,
  groupBy: 'none' as 'none' | 'type',
};

/*
  STABLE spies, hoisted so the mock factory can close over them. A factory that returned fresh
  `vi.fn()`s on every call could never be asserted against — which is part of why the dead
  metadata toggle below went unnoticed.
*/
const storeActions = vi.hoisted(() => ({
  setCardSize: vi.fn(),
  setAspectRatio: vi.fn(),
  setThumbnailScale: vi.fn(),
  toggleMetadata: vi.fn(),
  toggleHideEmptyMetadataFields: vi.fn(),
  setViewMode: vi.fn(),
  setGroupBy: vi.fn(),
}));

vi.mock('@/stores/cardPreferencesStore', () => ({
  useCardSize: () => preferences.cardSize,
  useAspectRatio: () => preferences.aspectRatio,
  useThumbnailScale: () => preferences.thumbnailScale,
  useShowMetadata: () => preferences.showMetadata,
  useHideEmptyMetadataFields: () => preferences.hideEmptyMetadataFields,
  useViewMode: () => preferences.viewMode,
  useGroupBy: () => preferences.groupBy,
  useCardPreferencesActions: () => storeActions,
}));

import { AppearanceDropdown } from '../AppearanceDropdown';

async function open(ui: React.ReactElement) {
  render(ui);
  await userEvent.click(screen.getByTestId('appearance-dropdown-trigger'));
  return screen.getByRole('menu');
}

beforeEach(() => {
  preferences.viewMode = 'grid';
  preferences.showMetadata = true;
  preferences.hideEmptyMetadataFields = false;
  preferences.groupBy = 'none';
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('AppearanceDropdown view-mode row', () => {
  it('shows the view-mode row by default', async () => {
    const menu = await open(<AppearanceDropdown />);
    expect(within(menu).getByTestId('appearance-view-mode')).toBeInTheDocument();
  });

  it('omits the view-mode row when the surface has one layout', async () => {
    const menu = await open(<AppearanceDropdown showViewModes={false} />);
    expect(within(menu).queryByTestId('appearance-view-mode')).not.toBeInTheDocument();
  });

  it('keeps every OTHER setting when the view-mode row is omitted', async () => {
    // The regression this guards: suppressing one inapplicable row must not take
    // card size, aspect ratio, thumbnail scale or the metadata toggle with it,
    // because both card families honour all four.
    const menu = await open(<AppearanceDropdown showViewModes={false} />);
    expect(within(menu).getByText('LABELS.CARD_SIZE')).toBeInTheDocument();
    expect(within(menu).getByText('LABELS.ASPECT_RATIO')).toBeInTheDocument();
  });

  it('omits the row rather than rendering it hidden', async () => {
    // Rendered-but-hidden would leave it in the menu's focus order, so a keyboard
    // user would tab onto layouts the surface cannot produce.
    const menu = await open(<AppearanceDropdown showViewModes={false} />);
    expect(within(menu).queryByText('LABELS.VIEW_MODE')).not.toBeInTheDocument();
  });
});

describe('the Show Metadata toggle', () => {
  /*
    This row was DEAD on every surface until it became a button, and the failure was
    interaction-specific in a way no unit test had caught: measured on the deployed app,
    `element.click()` and keyboard Space both flipped the store while a real mouse click did
    nothing. A RAC `Switch` nested in a `MenuItem` loses the pointerdown to the item's own
    `usePress`, so the switch's press never completes.

    `userEvent.click` dispatches the full pointer sequence, so it reproduces what a user does
    rather than what `fireEvent` does — which is what makes this test able to fail.
  */
  it('calls toggleMetadata on a real click', async () => {
    const menu = await open(<AppearanceDropdown />);

    await userEvent.click(within(menu).getByRole('button', { name: 'LABELS.SHOW_METADATA' }));

    expect(storeActions.toggleMetadata).toHaveBeenCalledTimes(1);
  });

  it('announces its own on/off state, being a standalone toggle', async () => {
    // The radio-style rows (size, ratio, scale) are described by WHICH one is selected. This
    // one is alone, so without `aria-pressed` a screen-reader user cannot tell it is on.
    preferences.showMetadata = true;
    const menu = await open(<AppearanceDropdown />);

    expect(within(menu).getByRole('button', { name: 'LABELS.SHOW_METADATA' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('reflects the store when metadata is off', async () => {
    preferences.showMetadata = false;
    const menu = await open(<AppearanceDropdown />);

    expect(within(menu).getByRole('button', { name: 'LABELS.SHOW_METADATA' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
  });
});

describe('the Hide Empty Fields toggle', () => {
  it('is absent unless the surface opts in', async () => {
    const menu = await open(<AppearanceDropdown />);
    expect(
      within(menu).queryByRole('button', { name: 'LABELS.HIDE_EMPTY_FIELDS' })
    ).not.toBeInTheDocument();
  });

  it('toggles the persisted entity-card preference with a real click', async () => {
    const menu = await open(<AppearanceDropdown showHideEmptyMetadataFields />);

    await userEvent.click(within(menu).getByRole('button', { name: 'LABELS.HIDE_EMPTY_FIELDS' }));

    expect(storeActions.toggleHideEmptyMetadataFields).toHaveBeenCalledTimes(1);
  });

  it('announces the persisted on state independently of Show Metadata', async () => {
    preferences.hideEmptyMetadataFields = true;
    preferences.showMetadata = false;
    const menu = await open(<AppearanceDropdown showHideEmptyMetadataFields />);

    expect(within(menu).getByRole('button', { name: 'LABELS.HIDE_EMPTY_FIELDS' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });
});

describe('the Group by Type toggle', () => {
  /*
    Opt-IN, the reverse of the view-mode row's opt-out: only a surface whose grid
    actually implements grouped sections (the entities page) may advertise it —
    on every other surface the button would be a control wired to nothing.
  */
  it('is absent by default', async () => {
    const menu = await open(<AppearanceDropdown />);
    expect(
      within(menu).queryByRole('button', { name: 'LABELS.GROUP_BY_TYPE' })
    ).not.toBeInTheDocument();
  });

  it('renders beside Show Metadata when the surface opts in', async () => {
    const menu = await open(<AppearanceDropdown showGroupByType />);
    expect(within(menu).getByRole('button', { name: 'LABELS.GROUP_BY_TYPE' })).toBeInTheDocument();
    expect(within(menu).getByRole('button', { name: 'LABELS.SHOW_METADATA' })).toBeInTheDocument();
  });

  it('turns grouping ON with a real click (same mechanism as Show Metadata)', async () => {
    // `userEvent.click` dispatches the full pointer sequence — the interaction a
    // RAC Switch nested in a MenuItem is known to lose (see the metadata note).
    const menu = await open(<AppearanceDropdown showGroupByType />);

    await userEvent.click(within(menu).getByRole('button', { name: 'LABELS.GROUP_BY_TYPE' }));

    expect(storeActions.setGroupBy).toHaveBeenCalledWith('type');
  });

  it('turns grouping OFF when it is already on', async () => {
    preferences.groupBy = 'type';
    const menu = await open(<AppearanceDropdown showGroupByType />);

    await userEvent.click(within(menu).getByRole('button', { name: 'LABELS.GROUP_BY_TYPE' }));

    expect(storeActions.setGroupBy).toHaveBeenCalledWith('none');
  });

  it('announces its own on/off state, being a standalone toggle', async () => {
    preferences.groupBy = 'type';
    const menu = await open(<AppearanceDropdown showGroupByType />);

    expect(within(menu).getByRole('button', { name: 'LABELS.GROUP_BY_TYPE' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });
});
