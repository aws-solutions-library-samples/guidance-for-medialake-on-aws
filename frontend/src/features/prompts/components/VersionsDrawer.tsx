/**
 * Versions drawer — right-side panel listing the draft + published versions.
 *
 * Replaces the old Versions/Aliases tabs: select up to two entries and compare
 * (opens the Monaco diff), view a version's content, set an alias / roll back
 * (alias repoint), deprecate, and remove aliases — all without leaving the
 * main editor page.
 */

import { useCallback, useMemo, useState } from 'react';
import { Ban, Eye, GitCompareArrows, Tag, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Chip, Dialog, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { useAliases, useDeleteAlias, useDeprecateVersion, useDraft, useVersions } from '../api';
import { usePromptPermissions } from '../hooks/usePromptPermissions';
import { formatReleaseDate } from '@/shared/utils';
import { formatDate } from '../utils/format';
import type { PromptVersion, PromptVersionStatus } from '../types';
import { VersionDetailDialog } from './VersionDetailDialog';
import { RollbackDialog } from './RollbackDialog';
import { DeprecateVersionDialog } from './DeprecateVersionDialog';
import { CompareVersionsDialog } from './CompareVersionsDialog';

const DRAFT_ID = 'draft';

const VERSION_STATUS_CLASSES: Record<PromptVersionStatus, string> = {
  published: 'bg-status-success-bg text-status-success-text',
  deprecated: 'bg-status-warning-bg text-status-warning-text',
};

interface VersionsDrawerProps {
  promptId: string;
  onClose: () => void;
}

export function VersionsDrawer({ promptId, onClose }: VersionsDrawerProps) {
  const { t } = useI18n(['prompts', 'common']);
  const { canPublish } = usePromptPermissions();

  const { data: versions, isLoading } = useVersions(promptId);
  const { data: draft } = useDraft(promptId);
  const { data: aliases } = useAliases(promptId);

  const deprecateMutation = useDeprecateVersion(promptId);
  const deleteAliasMutation = useDeleteAlias(promptId);

  const [selected, setSelected] = useState<string[]>([]);
  const [viewTarget, setViewTarget] = useState<PromptVersion | null>(null);
  const [aliasTarget, setAliasTarget] = useState<PromptVersion | null>(null);
  const [deprecateTarget, setDeprecateTarget] = useState<PromptVersion | null>(null);
  const [compareOpen, setCompareOpen] = useState(false);

  const sortedVersions = useMemo(
    () => [...(versions ?? [])].sort((a, b) => b.version - a.version),
    [versions]
  );

  const aliasesByVersion = useMemo(() => {
    const map: Record<number, string[]> = {};
    Object.entries(aliases ?? {}).forEach(([name, ver]) => {
      // `??=` keeps the React Compiler from optimizing the whole component.
      const names = map[ver] ?? (map[ver] = []);
      names.push(name);
    });
    return map;
  }, [aliases]);

  const toggleSelect = useCallback((id: string) => {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id].slice(-2)
    );
  }, []);

  const handleDeprecate = useCallback(
    (message: string) => {
      if (!deprecateTarget) return;
      deprecateMutation.mutate(
        { version: deprecateTarget.version, message },
        {
          onSuccess: () => {
            setDeprecateTarget(null);
            toast.success(t('TOAST.VERSION_DEPRECATED'));
          },
          onError: () => toast.error(t('TOAST.VERSION_DEPRECATE_FAILED')),
        }
      );
    },
    [deprecateTarget, deprecateMutation, t]
  );

  const handleDeleteAlias = useCallback(
    (alias: string) => {
      deleteAliasMutation.mutate(alias, {
        onSuccess: () => toast.success(t('TOAST.ALIAS_DELETED')),
        onError: () => toast.error(t('TOAST.ALIAS_DELETE_FAILED')),
      });
    },
    [deleteAliasMutation, t]
  );

  const selectedClass = (id: string) =>
    selected.includes(id) ? 'ring-2 ring-[var(--color-primary)] border-[var(--color-primary)]' : '';

  return (
    <Dialog isOpen onClose={onClose} placement="right" size="xl" aria-label={t('VERSIONS.TITLE')}>
      <div className="flex flex-col h-full">
        <div className="flex items-center justify-between gap-4 pb-4 border-b border-border">
          <div>
            <h2 className="text-lg font-semibold text-text">{t('VERSIONS.TITLE')}</h2>
            <p className="text-xs text-text-secondary mt-0.5">{t('VERSIONS.SELECT_HINT')}</p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setCompareOpen(true)}
              isDisabled={selected.length !== 2}
            >
              <GitCompareArrows className="w-4 h-4 mr-1" />
              {t('VERSIONS.COMPARE')}
            </Button>
            <Button isIconOnly variant="ghost" onPress={onClose} aria-label={t('VERSIONS.CLOSE')}>
              <X className="w-4 h-4" />
            </Button>
          </div>
        </div>

        {isLoading ? (
          <div className="flex justify-center py-12">
            <Spinner size="lg" />
          </div>
        ) : (
          <div className="flex-1 overflow-auto py-4 space-y-2">
            {draft ? (
              <Surface
                variant="raised"
                role="button"
                tabIndex={0}
                onClick={() => toggleSelect(DRAFT_ID)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggleSelect(DRAFT_ID);
                  }
                }}
                className={`cursor-pointer p-3 ${selectedClass(DRAFT_ID)}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-text">{t('VERSIONS.DRAFT_LABEL')}</span>
                  <span className="text-xs text-text-secondary">{formatDate(draft.updatedAt)}</span>
                </div>
              </Surface>
            ) : null}

            {sortedVersions.length === 0 && !draft ? (
              <div className="text-center py-12">
                <p className="text-sm text-text">{t('VERSIONS.EMPTY')}</p>
                <p className="text-xs text-text-secondary mt-1">{t('VERSIONS.EMPTY_DESC')}</p>
              </div>
            ) : null}

            {sortedVersions.map((version) => {
              const id = String(version.version);
              const aliasNames = aliasesByVersion[version.version] ?? [];
              const isDeprecated = version.status === 'deprecated';
              return (
                <Surface key={id} variant="raised" className={`p-3 ${selectedClass(id)}`}>
                  <div className="flex items-start gap-2">
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => toggleSelect(id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          toggleSelect(id);
                        }
                      }}
                      className="flex-1 min-w-0 cursor-pointer"
                    >
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-mono text-sm text-text">
                          {t('CATALOG.VERSION_SHORT', { version: version.version })}
                        </span>
                        <Chip size="sm" className={VERSION_STATUS_CLASSES[version.status] ?? ''}>
                          {t(`VERSIONS.STATUS_${isDeprecated ? 'DEPRECATED' : 'PUBLISHED'}`)}
                        </Chip>
                        {aliasNames.map((name) => (
                          <Chip key={name} size="sm" className="bg-primary/15 text-primary gap-1">
                            <Tag className="w-3 h-3" />
                            {name}
                            {/* `latest` is reserved — the backend always rejects
                                deleting it (PROMPTS-010), so don't offer the X. */}
                            {canPublish && name !== 'latest' ? (
                              <button
                                type="button"
                                aria-label={t('ALIASES.DELETE')}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleDeleteAlias(name);
                                }}
                                className="ml-0.5 text-primary/70 hover:text-primary"
                              >
                                <X className="w-3 h-3" />
                              </button>
                            ) : null}
                          </Chip>
                        ))}
                      </div>
                      {version.releaseNotes ? (
                        <p className="text-sm text-text-secondary mt-1 line-clamp-2">
                          {version.releaseNotes}
                        </p>
                      ) : null}
                      <p className="text-xs text-text-secondary mt-1">
                        {formatReleaseDate(version.releasedAt)}
                      </p>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Button
                        isIconOnly
                        variant="ghost"
                        size="sm"
                        aria-label={t('VERSIONS.VIEW')}
                        onPress={() => setViewTarget(version)}
                      >
                        <Eye size={16} />
                      </Button>
                      {canPublish ? (
                        <Button
                          isIconOnly
                          variant="ghost"
                          size="sm"
                          aria-label={t('VERSIONS.SET_ALIAS')}
                          onPress={() => setAliasTarget(version)}
                        >
                          <Tag size={16} />
                        </Button>
                      ) : null}
                      {canPublish && !isDeprecated ? (
                        <Button
                          isIconOnly
                          variant="ghost"
                          size="sm"
                          aria-label={t('VERSIONS.DEPRECATE')}
                          onPress={() => setDeprecateTarget(version)}
                          className="text-status-error-text"
                        >
                          <Ban size={16} />
                        </Button>
                      ) : null}
                    </div>
                  </div>
                </Surface>
              );
            })}
          </div>
        )}
      </div>

      {viewTarget ? (
        <VersionDetailDialog version={viewTarget} onClose={() => setViewTarget(null)} />
      ) : null}
      {aliasTarget ? (
        <RollbackDialog
          promptId={promptId}
          version={aliasTarget.version}
          existingAliases={aliases ?? {}}
          onClose={() => setAliasTarget(null)}
        />
      ) : null}
      {deprecateTarget ? (
        <DeprecateVersionDialog
          isPending={deprecateMutation.isPending}
          version={deprecateTarget.version}
          onClose={() => setDeprecateTarget(null)}
          onConfirm={handleDeprecate}
        />
      ) : null}
      {compareOpen ? (
        <CompareVersionsDialog
          versions={versions ?? []}
          draft={draft}
          initialLeftId={selected[0]}
          initialRightId={selected[1]}
          onClose={() => setCompareOpen(false)}
        />
      ) : null}
    </Dialog>
  );
}
