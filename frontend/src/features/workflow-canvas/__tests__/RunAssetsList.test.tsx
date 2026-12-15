/**
 * RunAssetsList — Unit Tests.
 *
 * The execution record names assets by id only, so titles are looked up. Three
 * things matter: nothing is looked up until the section is opened, an asset whose
 * title cannot be read still shows its id, and a titled asset keeps its id beside
 * the title for the reader who needs to quote it.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const { titlesMock } = vi.hoisted(() => ({ titlesMock: vi.fn() }));
vi.mock('@/features/entities/api/assetTitles', () => ({ useAssetTitles: titlesMock }));

import { RunAssetsList } from '../components/RunAssetsList';

describe('RunAssetsList', () => {
  beforeEach(() => {
    titlesMock.mockReset();
    titlesMock.mockReturnValue({});
  });

  it('looks nothing up while the section is shut', () => {
    render(<RunAssetsList assetIds={['a-1', 'a-2']} onPreview={() => {}} />);
    // Called, but with no ids: a request per asset waits for the reader to open it.
    expect(titlesMock).toHaveBeenLastCalledWith([]);
  });

  it('looks the assets up once the section is opened', async () => {
    render(<RunAssetsList assetIds={['a-1', 'a-2']} onPreview={() => {}} />);
    await userEvent.click(screen.getByText('PIPELINES.EXECUTIONS.TABLE.ASSETS'));
    expect(titlesMock).toHaveBeenLastCalledWith(['a-1', 'a-2']);
  });

  it('shows the title with the id beside it', () => {
    titlesMock.mockReturnValue({ 'a-1': 'Interview, take 2' });
    render(<RunAssetsList assetIds={['a-1']} onPreview={() => {}} />);
    expect(screen.getByTestId('run-asset-title')).toHaveTextContent('Interview, take 2');
    expect(screen.getByTestId('run-asset')).toHaveTextContent('a-1');
  });

  it('shows the id on its own when no title could be read', () => {
    render(<RunAssetsList assetIds={['a-1']} onPreview={() => {}} />);
    expect(screen.queryByTestId('run-asset-title')).not.toBeInTheDocument();
    expect(screen.getByTestId('run-asset')).toHaveTextContent('a-1');
  });

  it('previews the asset by its id, whatever the row shows', async () => {
    titlesMock.mockReturnValue({ 'a-1': 'Interview, take 2' });
    const onPreview = vi.fn();
    render(<RunAssetsList assetIds={['a-1']} onPreview={onPreview} />);
    await userEvent.click(screen.getByTestId('run-asset'));
    expect(onPreview).toHaveBeenCalledWith('a-1');
  });

  it('says so when the run touched no assets', () => {
    render(<RunAssetsList assetIds={[]} onPreview={() => {}} />);
    expect(screen.getByText('PIPELINES.EXECUTIONS.TABLE.ASSETS_NONE')).toBeInTheDocument();
  });
});
