/**
 * Read-only dialog showing one published version's metadata + full content.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Dialog } from '@/shared/components/ui/primitives';
import { formatReleaseDate } from '@/shared/utils';
import type { PromptVersion } from '../types';
import { VersionContentView } from './VersionContentView';

interface VersionDetailDialogProps {
  version: PromptVersion;
  onClose: () => void;
}

export function VersionDetailDialog({ version, onClose }: VersionDetailDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const isDeprecated = version.status === 'deprecated';

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="xl"
      aria-label={t('VERSION_DETAIL.TITLE', { version: version.version })}
    >
      <div className="space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <h2 className="text-lg font-semibold text-text">
            {t('VERSION_DETAIL.TITLE', { version: version.version })}
          </h2>
          <Chip
            size="sm"
            className={
              isDeprecated
                ? 'bg-status-warning-bg text-status-warning-text'
                : 'bg-status-success-bg text-status-success-text'
            }
          >
            {t(`VERSIONS.STATUS_${isDeprecated ? 'DEPRECATED' : 'PUBLISHED'}`)}
          </Chip>
          {version.releasedAt ? (
            <span className="text-xs text-text-secondary">
              {formatReleaseDate(version.releasedAt)}
            </span>
          ) : null}
        </div>

        {version.releaseNotes ? (
          <p className="text-sm text-text-secondary">{version.releaseNotes}</p>
        ) : null}
        {version.deprecationMessage ? (
          <p className="text-sm text-status-warning-text">{version.deprecationMessage}</p>
        ) : null}

        <div className="max-h-[60vh] overflow-auto">
          <VersionContentView content={version} />
        </div>

        <div className="flex justify-end pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
