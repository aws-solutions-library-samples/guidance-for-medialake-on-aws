/**
 * Starter: a tour of the Spaces SDK, one entry point at a time.
 *
 *   ui      Surface, Badge, ToggleButton: the themed page and its controls
 *   media   (in AssetShelf, PlayerDialog) asset cards, the grid and the video player
 *   data    (in AssetShelf) useAssetBrowse, and PermissionGate here
 *   shell   TopBarSlot, useSpacePreference, useSpaceT, useSpaceTitle
 *   agents  ChatPanel
 *
 * A Space imports only the five entry points, `react` and files in its own folder.
 */
import { useState } from 'react';
import { PermissionGate } from '@medialake/spaces-sdk/data';
import { ChatPanel } from '@medialake/spaces-sdk/agents';
import {
  TopBarSlot,
  useSpacePreference,
  useSpaceT,
  useSpaceTitle,
} from '@medialake/spaces-sdk/shell';
import { Badge, Surface, ToggleButton } from '@medialake/spaces-sdk/ui';
import { AssetShelf } from './components/AssetShelf';

export default function StarterSpace() {
  const t = useSpaceT();
  // Names this Space's row in the user's recent sessions. Without it the shell builds a title.
  useSpaceTitle(t('TITLE'));
  const compact = useSpacePreference<boolean>('compact');
  const [saveFailed, setSaveFailed] = useState(false);

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
      <TopBarSlot>
        <ToggleButton
          size="sm"
          isSelected={compact.value === true}
          isDisabled={compact.isLoading}
          onChange={(next) => {
            setSaveFailed(false);
            compact.set(next).catch(() => setSaveFailed(true));
          }}
        >
          {t('COMPACT.LABEL')}
        </ToggleButton>
      </TopBarSlot>

      <Surface variant="card" className="flex flex-col gap-1 p-4">
        <div className="flex items-center gap-2">
          <h1 className="text-lg font-semibold text-[var(--color-text)]">{t('TITLE')}</h1>
          <Badge variant="primary">{t('EXAMPLE')}</Badge>
        </div>
        <p className="text-sm text-[var(--color-text-secondary)]">{t('INTRO')}</p>
        <p className="text-xs text-[var(--color-text-secondary)]">{t('CHAT.HINT')}</p>
        {(saveFailed || compact.isError) && (
          <p role="alert" className="text-xs text-status-error-text">
            {t('COMPACT.SAVE_FAILED')}
          </p>
        )}
      </Surface>

      <PermissionGate
        action="read"
        subject="Asset"
        showFallback
        fallback={
          <p className="text-sm text-[var(--color-text-secondary)]">{t('PERMISSION.NO_READ')}</p>
        }
      >
        <AssetShelf compact={compact.value === true} />
      </PermissionGate>

      <ChatPanel />
    </div>
  );
}
