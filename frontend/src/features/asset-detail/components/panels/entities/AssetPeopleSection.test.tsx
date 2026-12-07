/**
 * Tests for AssetPeopleSection — who appears in this asset.
 *
 * The panel exists because the `appearances.people` lane answers *when* somebody is on
 * screen and cannot answer *who is in this asset* without grouping every row. So the tests
 * are about the two ways that summary could mislead:
 *
 * * **A person whose entity has been erased stays in the list, nameless.** Dropping the row
 *   would make the screen-time totals not add up, and the totals are the point.
 * * **An asset with nobody in it renders nothing at all** — that is most of a library, and a
 *   permanent empty card on every asset is noise. So is an error card for a deployment
 *   whose Entity Service predates the rollup route.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseAssetPeople = vi.fn();
const mockNavigate = vi.fn();

vi.mock('@/features/entities', () => ({
  useAssetPeople: () => mockUseAssetPeople(),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button disabled={isDisabled} onClick={onPress}>
      {children}
    </button>
  ),
}));

vi.mock('@/shared/utils', () => ({
  formatDuration: (seconds: number | null | undefined) =>
    seconds == null || !Number.isFinite(seconds) ? '' : `${Math.round(seconds)}s`,
}));

import { AssetPeopleSection } from './AssetPeopleSection';

function person(overrides: Record<string, unknown> = {}) {
  return {
    entityId: 'e-1',
    name: 'Jane Doe',
    appearanceCount: 4,
    screenTimeMs: 42_000,
    ...overrides,
  };
}

function result(people: Array<Record<string, unknown>>) {
  return { data: people, isLoading: false, isError: false };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('AssetPeopleSection', () => {
  it('lists people with their screen time and appearance count', () => {
    mockUseAssetPeople.mockReturnValue(result([person()]));

    render(<AssetPeopleSection assetId="asset-1" />);

    expect(screen.getByText('Jane Doe')).toBeInTheDocument();
    expect(screen.getByText(/42s/)).toBeInTheDocument();
    expect(screen.getByText(/PERSON_APPEARANCES/)).toHaveTextContent('"count":4');
  });

  it('preserves the order the server ranked them in', () => {
    mockUseAssetPeople.mockReturnValue(
      result([
        person({ entityId: 'e-top', name: 'Top Billing', screenTimeMs: 90_000 }),
        person({ entityId: 'e-low', name: 'Walk On', screenTimeMs: 1_000 }),
      ])
    );

    render(<AssetPeopleSection assetId="asset-1" />);

    const rows = screen.getAllByTestId(/^asset-person-/);
    expect(rows.map((row) => row.getAttribute('data-testid'))).toEqual([
      'asset-person-e-top',
      'asset-person-e-low',
    ]);
  });

  it('keeps an erased person in the list without a name', () => {
    mockUseAssetPeople.mockReturnValue(result([person({ entityId: 'e-gone', name: '' })]));

    render(<AssetPeopleSection assetId="asset-1" />);

    // The screen time was really spent; dropping the row would make the totals wrong.
    expect(screen.getByTestId('asset-person-e-gone')).toBeInTheDocument();
    expect(screen.getByText('e-gone')).toBeInTheDocument();
  });

  it('navigates to the identity page', async () => {
    const userEvent = (await import('@testing-library/user-event')).default;
    mockUseAssetPeople.mockReturnValue(result([person()]));

    render(<AssetPeopleSection assetId="asset-1" />);
    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.SHELL.ENTITIES.OPEN' }));

    expect(mockNavigate).toHaveBeenCalledOnce();
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'e-1' },
    });

    mockNavigate.mockClear();
    await userEvent.click(screen.getByTestId('asset-person-e-1'));
    expect(mockNavigate).toHaveBeenCalledOnce();
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'e-1' },
    });
  });

  it('renders nothing for an asset with nobody in it', () => {
    mockUseAssetPeople.mockReturnValue(result([]));

    const { container } = render(<AssetPeopleSection assetId="asset-1" />);

    // Most of a library. An empty card on every asset would be noise.
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the read fails', () => {
    mockUseAssetPeople.mockReturnValue({ data: [], isLoading: false, isError: true });

    const { container } = render(<AssetPeopleSection assetId="asset-1" />);

    // A deployment whose Entity Service predates the rollup route is the same non-answer as
    // an asset with no faces, and neither deserves an error card.
    expect(container).toBeEmptyDOMElement();
  });

  it('shows a loading state while the read is in flight', () => {
    mockUseAssetPeople.mockReturnValue({ data: [], isLoading: true, isError: false });

    render(<AssetPeopleSection assetId="asset-1" />);

    expect(screen.getByText('APP.LOADING')).toBeInTheDocument();
  });

  it('renders a still image appearance, whose screen time is zero', () => {
    mockUseAssetPeople.mockReturnValue(result([person({ screenTimeMs: 0, appearanceCount: 1 })]));

    render(<AssetPeopleSection assetId="asset-1" />);

    // A photograph is a zero-length range at t=0. "0s" says present; an empty cell would
    // read as missing data.
    expect(screen.getByText(/0s/)).toBeInTheDocument();
  });
});
