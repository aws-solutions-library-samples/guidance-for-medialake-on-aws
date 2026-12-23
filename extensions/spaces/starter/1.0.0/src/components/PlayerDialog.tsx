import type { ComponentProps } from 'react';
import { OmakaseAudioPlayer, OmakaseVideoPlayer } from '@medialake/spaces-sdk/media';
import { useSpaceT } from '@medialake/spaces-sdk/shell';
import { Button, Dialog } from '@medialake/spaces-sdk/ui';

export interface PlayableFile {
  id: string;
  name: string;
  /** The managed viewing proxy of the file (the media plane's unsigned path). */
  url: string;
  kind: string;
}

type PlayerAsset = ComponentProps<typeof OmakaseVideoPlayer>['asset'];

/** Plays one file in a dialog. Audio gets the audio player; everything else the video player. */
export function PlayerDialog({
  file,
  onClose,
}: {
  file: PlayableFile | null;
  onClose: () => void;
}) {
  const t = useSpaceT();
  // shortcut: the player takes the application's full asset record, which a Space cannot
  // build from the SDK alone; the player reads only these fields. Upgrade when the data entry
  // point offers an asset read that returns the full record.
  const asset = file
    ? ({
        assetId: file.id,
        name: file.name,
        type: file.kind,
        status: 'active',
        size: 0,
        url: file.url,
      } as unknown as PlayerAsset)
    : null;

  return (
    <Dialog isOpen={file !== null} onClose={onClose} size="xl" aria-label={t('PLAYER.TITLE')}>
      {asset && file && (
        <div className="flex flex-col gap-3">
          <h2 className="truncate text-base font-semibold text-[var(--color-text)]">{file.name}</h2>
          <div className="aspect-video w-full">
            {file.kind === 'audio' ? (
              <OmakaseAudioPlayer asset={asset} embedded />
            ) : (
              <OmakaseVideoPlayer asset={asset} embedded />
            )}
          </div>
          <Button variant="outline" size="sm" className="self-end" onPress={onClose}>
            {t('PLAYER.CLOSE')}
          </Button>
        </div>
      )}
    </Dialog>
  );
}
