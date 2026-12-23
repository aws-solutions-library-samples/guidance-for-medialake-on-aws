/**
 * Versions tab: the published versions newest first with their labels,
 * bump and release notes; move a label; copy a version to a new prompt; and a diff
 * of any two versions (prose in the text diff, structure in the grid).
 */

import { lazy, Suspense, useMemo, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import {
  Button,
  Chip,
  Input,
  Select,
  SelectItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { StructuredDiffGrid } from '@/shared/components/diff';
import { useDeleteLabel, useDuplicatePrompt, useSetLabel, useVersions } from '../api';
import { usePromptPermissions } from '../hooks/usePromptPermissions';
import { formatDateTime } from '../utils/format';
import { bodyToText, structureOf } from '../utils/diff';
import type { Prompt, PromptVersion } from '../types';

const DiffViewer = lazy(() =>
  import('@/shared/components/diff/DiffViewer').then((m) => ({ default: m.DiffViewer }))
);

interface VersionsTabProps {
  prompt: Prompt;
}

export function VersionsTab({ prompt }: VersionsTabProps) {
  const { t } = useI18n(['prompts', 'common']);
  const navigate = useNavigate();
  const { canEdit, canPublish } = usePromptPermissions();
  const { data: versions, isLoading } = useVersions(prompt.promptId);
  const setLabel = useSetLabel(prompt.promptId);
  const deleteLabel = useDeleteLabel(prompt.promptId);
  const duplicate = useDuplicatePrompt();
  const [compare, setCompare] = useState<[string, string] | null>(null);
  const [newLabel, setNewLabel] = useState<{ version: string; label: string } | null>(null);

  const labelsByVersion = useMemo(() => {
    const out = new Map<string, string[]>();
    for (const [label, version] of Object.entries(prompt.labels ?? {})) {
      out.set(version, [...(out.get(version) ?? []), label]);
    }
    return out;
  }, [prompt.labels]);

  const sorted = useMemo(
    () => (versions ?? []).slice().sort((a, b) => compareSemver(b.version, a.version)),
    [versions]
  );
  const byVersion = useMemo(() => new Map(sorted.map((v) => [v.version, v])), [sorted]);

  const move = (label: string, version: string) =>
    setLabel.mutate(
      { label, version, confirm: true },
      {
        onSuccess: () => toast.success(t('VERSIONS.LABEL_MOVED', { label, version })),
        onError: (e) => toast.error(e instanceof Error ? e.message : t('VERSIONS.LABEL_FAILED')),
      }
    );

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }
  if (sorted.length === 0) {
    return <p className="py-8 text-center text-sm text-text-secondary">{t('VERSIONS.EMPTY')}</p>;
  }

  const left = compare ? byVersion.get(compare[0]) : undefined;
  const right = compare ? byVersion.get(compare[1]) : undefined;

  return (
    <div className="flex flex-col gap-4" data-testid="versions-tab">
      <ul className="flex flex-col gap-2">
        {sorted.map((version) => {
          const labels = labelsByVersion.get(version.version) ?? [];
          return (
            <li
              key={version.version}
              className="rounded-lg border border-border bg-surface p-3"
              data-testid={`version-${version.version}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-sm font-semibold text-text">
                    {version.version}
                  </span>
                  <Chip size="sm" className="bg-surface-elevated-bg text-text-secondary">
                    {t(`BUMP.${version.bump.toUpperCase()}`)}
                  </Chip>
                  {labels.map((label) => (
                    <Chip
                      key={label}
                      size="sm"
                      className={
                        label === 'latest'
                          ? 'bg-primary/15 text-primary'
                          : 'bg-status-info-bg text-status-info-text'
                      }
                    >
                      {label}
                      {label !== 'latest' && canPublish && (
                        <button
                          type="button"
                          className="ml-1"
                          aria-label={t('VERSIONS.REMOVE_LABEL', { label })}
                          onClick={() => deleteLabel.mutate(label)}
                        >
                          ×
                        </button>
                      )}
                    </Chip>
                  ))}
                </div>
                <span className="text-xs text-text-secondary">
                  {formatDateTime(version.publishedAt)} · {version.publishedBy}
                </span>
              </div>
              {version.releaseNotes && (
                <p className="mt-1 text-sm text-text-secondary">{version.releaseNotes}</p>
              )}
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {canPublish && (
                  <Select
                    aria-label={t('VERSIONS.MOVE_LABEL_HERE')}
                    placeholder={t('VERSIONS.MOVE_LABEL_HERE')}
                    items={[
                      ...Object.keys(prompt.labels ?? {})
                        .filter((l) => l !== 'latest' && !labels.includes(l))
                        .map((id) => ({ id, label: id })),
                      { id: '__new__', label: t('VERSIONS.NEW_LABEL') },
                    ]}
                    selectedKey={null}
                    onSelectionChange={(key) => {
                      if (!key) return;
                      if (key === '__new__') setNewLabel({ version: version.version, label: '' });
                      else move(String(key), version.version);
                    }}
                  >
                    {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                  </Select>
                )}
                {newLabel?.version === version.version && (
                  <form
                    className="flex items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (newLabel.label.trim()) move(newLabel.label.trim(), version.version);
                      setNewLabel(null);
                    }}
                  >
                    <Input
                      aria-label={t('VERSIONS.NEW_LABEL')}
                      size="sm"
                      value={newLabel.label}
                      onChange={(label) => setNewLabel({ ...newLabel, label })}
                      autoFocus
                    />
                    <Button size="sm" type="submit">
                      {t('common:SAVE')}
                    </Button>
                  </form>
                )}
                {canEdit && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onPress={() =>
                      duplicate.mutate(
                        {
                          promptId: prompt.promptId,
                          name: `${prompt.name} (${version.version})`,
                          version: version.version,
                        },
                        {
                          onSuccess: (created) =>
                            navigate({
                              to: '/workflows/prompts/$promptId',
                              params: { promptId: created.promptId },
                            }),
                          onError: () => toast.error(t('TOAST.DUPLICATE_FAILED')),
                        }
                      )
                    }
                  >
                    {t('VERSIONS.COPY_TO_NEW')}
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() =>
                    setCompare(
                      compare && compare[1] === version.version
                        ? null
                        : [compare?.[1] ?? sorted[0].version, version.version]
                    )
                  }
                >
                  {t('VERSIONS.COMPARE')}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>

      {left && right && left.version !== right.version && (
        <section className="flex flex-col gap-3" data-testid="versions-diff">
          <h3 className="text-sm font-semibold text-text">
            {t('VERSIONS.DIFF_TITLE', { left: left.version, right: right.version })}
          </h3>
          <Suspense fallback={<Spinner size="sm" />}>
            <DiffViewer
              original={bodyToText(left)}
              modified={bodyToText(right)}
              language="markdown"
              height={320}
            />
          </Suspense>
          <StructuredDiffGrid
            versions={[
              { id: left.version, value: structureOf(left), meta: left },
              { id: right.version, value: structureOf(right), meta: right },
            ]}
            renderHeader={(meta: PromptVersion) => (
              <span className="font-mono">{meta.version}</span>
            )}
            reorderable={false}
          />
        </section>
      )}
    </div>
  );
}

function compareSemver(a: string, b: string): number {
  const pa = a.split('.').map(Number);
  const pb = b.split('.').map(Number);
  for (let i = 0; i < 3; i += 1) {
    if ((pa[i] ?? 0) !== (pb[i] ?? 0)) return (pa[i] ?? 0) - (pb[i] ?? 0);
  }
  return 0;
}
