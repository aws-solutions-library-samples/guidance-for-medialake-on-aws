/** The `⋯` menu's Move to Trash and Merge items appear only when the page offers them. */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

import { HeaderActions } from '../HeaderActions';
import { ViewSurfaceProvider } from '../ViewSurfaceContext';
import { body } from './viewFixtures';

function mount(mergeEntity?: () => void, trashEntity?: () => void) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={() => {}}
        graphLaunch={{ launcherSection: false, available: false }}
        mergeEntity={mergeEntity}
        trashEntity={trashEntity}
      >
        <HeaderActions entityId="e1" body={body({ sections: [] })} summary={undefined} />
      </ViewSurfaceProvider>
    </QueryClientProvider>
  );
}

describe('header merge action', () => {
  it('opens the merge confirmation from the ⋯ menu', async () => {
    const mergeEntity = vi.fn();
    mount(mergeEntity);
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await userEvent.click(await screen.findByTestId('header-utility-MERGE'));
    expect(mergeEntity).toHaveBeenCalledTimes(1);
  });

  it('draws no merge item when the page does not offer it', async () => {
    mount(undefined);
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await screen.findByTestId('header-utility-COPY_LINK');
    expect(screen.queryByTestId('header-utility-MERGE')).not.toBeInTheDocument();
  });

  it('offers Move to Trash from the ⋯ menu when the page allows it', async () => {
    const trashEntity = vi.fn();
    mount(undefined, trashEntity);
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await userEvent.click(await screen.findByTestId('header-utility-TRASH'));
    expect(trashEntity).toHaveBeenCalledTimes(1);
  });

  it('draws no Move to Trash item without the delete permission', async () => {
    mount(vi.fn(), undefined);
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await screen.findByTestId('header-utility-MERGE');
    expect(screen.queryByTestId('header-utility-TRASH')).not.toBeInTheDocument();
  });
});
