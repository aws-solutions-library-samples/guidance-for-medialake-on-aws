/**
 * PlayMomentButton — plays one moment of an asset in place on the identity screen.
 *
 * One button for every place a moment can be played from (a piece of evidence, an asset a
 * person appears in, a voice clip), so they look and behave the same: pressed while its
 * moment is the one playing, and named by the asset and the time it opens at.
 */

import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { formatTimecode } from '@/shared/utils/format';
import { sameMoment, type PlayableMoment } from '../../utils/identity-screen';

/** What a surface needs to play moments in place: what is playing, and how to play. */
export interface MomentPlayback {
  /** The moment playing now, so its button reads as pressed. */
  playing: PlayableMoment | null;
  onPlay: (moment: PlayableMoment) => void;
}

export interface PlayMomentButtonProps extends MomentPlayback {
  moment: PlayableMoment;
  /** The asset's title; its id when the title could not be read. */
  title: string;
  className?: string;
}

export function PlayMomentButton({
  moment,
  title,
  playing,
  onPlay,
  className,
}: PlayMomentButtonProps) {
  const { t } = useI18n('review');
  const active = sameMoment(playing, moment);
  return (
    <Button
      size="sm"
      variant={active ? 'primary' : 'secondary'}
      isIconOnly
      aria-pressed={active}
      aria-label={
        moment.timeMs != null
          ? t('IDENTITY_SCREEN.PLAY_AT', { title, time: formatTimecode(moment.timeMs) })
          : t('IDENTITY_SCREEN.PLAY', { title })
      }
      onPress={() => onPlay(moment)}
      className={className}
    >
      <Play size={14} aria-hidden="true" />
    </Button>
  );
}
