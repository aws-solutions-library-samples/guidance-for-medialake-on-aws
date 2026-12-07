/**
 * CompareVersionsDialog — two prompt versions, read the two ways a prompt needs.
 *
 * A prompt is two kinds of thing. Its BODY is prose — segments of instruction —
 * and prose is read as a character-level text diff, so the body goes to Monaco.
 * Everything else — slots, template variables, output contract, invocation
 * context, category and modalities — is STRUCTURE, and structure is read field
 * by field, so it goes to the shared {@link StructuredDiffGrid}. One document
 * that folded both together made a slot rename look like a JSON blob rewrite and
 * buried a one-word body edit under it.
 *
 * Selection is two-way here (from / to). The grid takes any number of versions,
 * so widening this to four is a matter of replacing the two selects with a
 * multi-select; nothing below the selection changes.
 *
 * Either side can be a published version or the current draft, covering
 * version-vs-version and draft-vs-published.
 */

import { lazy, Suspense, useMemo, useState } from 'react';
import { X } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Select,
  SelectItem,
  Spinner,
  Surface,
  Tabs,
  TabList,
  Tab,
  TabPanel,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { StructuredDiffGrid } from '@/shared/components/diff';
import type { DiffVersion } from '@/shared/diff/structuredDiff';
import { useUserLabels } from '@/features/review/hooks/useUserLabels';
import { bodyToText, structureOf } from '../utils/diff';
import type { ComparableContent, PromptDraft, PromptVersion } from '../types';

// Lazy so Monaco only loads when the Body tab is actually shown.
const DiffViewer = lazy(() =>
  import('@/shared/components/diff/DiffViewer').then((module) => ({ default: module.DiffViewer }))
);

const DRAFT_ID = 'draft';

interface CompareVersionsDialogProps {
  versions: PromptVersion[];
  draft?: PromptDraft;
  /** Preselected ids ('draft' or a version number as string). */
  initialLeftId?: string;
  initialRightId?: string;
  onClose: () => void;
}

const EMPTY: ComparableContent = {
  segments: [],
  templateVariables: [],
  slots: [],
  outputContract: null,
  invocationContext: {
    invocationMode: 'single_shot',
    historyPolicy: { kind: 'none', window: null },
    toolBindings: [],
    guardrailRef: null,
  },
};

interface ColumnMeta {
  id: string;
  label: string;
  publishedBy?: string;
  releasedAt?: string;
}

export function CompareVersionsDialog({
  versions,
  draft,
  initialLeftId,
  initialRightId,
  onClose,
}: CompareVersionsDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  // A publisher is a person; show their name, not their id. The template
  // importer publishes as a service principal and stays as its literal label.
  const { resolveUser } = useUserLabels();

  const sortedVersions = useMemo(
    () => [...versions].sort((a, b) => b.version - a.version),
    [versions]
  );

  const options = useMemo(() => {
    const versionOptions = sortedVersions.map((version) => ({
      id: String(version.version),
      label: t('DIFF.VERSION_OPTION', { version: version.version }),
    }));
    return draft ? [{ id: DRAFT_ID, label: t('DIFF.DRAFT') }, ...versionOptions] : versionOptions;
  }, [sortedVersions, draft, t]);

  const latestId = sortedVersions[0] ? String(sortedVersions[0].version) : DRAFT_ID;
  const [leftId, setLeftId] = useState<string>(() => initialLeftId ?? latestId);
  const [rightId, setRightId] = useState<string>(
    () => initialRightId ?? (draft ? DRAFT_ID : latestId)
  );

  const resolve = (id: string): { content: ComparableContent; meta: ColumnMeta } => {
    if (id === DRAFT_ID && draft) {
      return { content: draft, meta: { id, label: t('DIFF.DRAFT') } };
    }
    const found = sortedVersions.find((version) => String(version.version) === id);
    return {
      content: found ?? EMPTY,
      meta: {
        id,
        label: t('DIFF.VERSION_OPTION', { version: id }),
        publishedBy: found?.publishedBy ? resolveUser(found.publishedBy) : undefined,
        releasedAt: found?.releasedAt,
      },
    };
  };

  const left = resolve(leftId);
  const right = resolve(rightId);

  // The same two versions feed both panes: structure to the grid, body to Monaco.
  const structureVersions = useMemo<DiffVersion<ColumnMeta>[]>(
    () => [
      { id: left.meta.id, value: structureOf(left.content), meta: left.meta },
      { id: right.meta.id, value: structureOf(right.content), meta: right.meta },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the ids; resolve() is pure over them
    [leftId, rightId, draft, sortedVersions, resolveUser]
  );
  const leftBody = bodyToText(left.content);
  const rightBody = bodyToText(right.content);
  const bodyChanged = leftBody !== rightBody;

  const renderHeader = (meta: ColumnMeta) => (
    <div className="flex flex-col">
      <span className="font-mono text-[12px] font-bold text-text">{meta.label}</span>
      {meta.publishedBy && (
        <span className="text-[10px] text-text-tertiary">{meta.publishedBy}</span>
      )}
    </div>
  );

  return (
    <Dialog isOpen onClose={onClose} size="full" aria-label={t('DIFF.TITLE')}>
      <div className="flex h-full flex-col">
        <div className="flex items-center justify-between gap-4 border-b border-border pb-4">
          <h2 className="text-lg font-semibold text-text">{t('DIFF.TITLE')}</h2>
          <Button isIconOnly variant="ghost" onPress={onClose} aria-label={t('ACTIONS.CANCEL')}>
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="grid grid-cols-2 gap-4 py-4">
          <Select
            label={t('DIFF.SELECT_LEFT')}
            items={options}
            selectedKey={leftId}
            onSelectionChange={ignoreCleared(setLeftId)}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <Select
            label={t('DIFF.SELECT_RIGHT')}
            items={options}
            selectedKey={rightId}
            onSelectionChange={ignoreCleared(setRightId)}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>

        <Tabs defaultSelectedKey="body" className="flex min-h-0 flex-1 flex-col">
          <TabList aria-label={t('DIFF.PANES')}>
            <Tab id="body">
              {t('DIFF.PANE_BODY')}
              {bodyChanged && (
                <span
                  aria-hidden
                  className="ml-1.5 inline-block h-1.5 w-1.5 rounded-full bg-primary align-middle"
                />
              )}
            </Tab>
            <Tab id="structure">{t('DIFF.PANE_STRUCTURE')}</Tab>
          </TabList>

          <TabPanel id="body" className="min-h-0 flex-1">
            <Surface variant="raised" className="h-full overflow-hidden rounded-lg">
              <Suspense
                fallback={
                  <div className="flex h-full items-center justify-center">
                    <Spinner size="lg" />
                  </div>
                }
              >
                <DiffViewer
                  original={leftBody}
                  modified={rightBody}
                  language="markdown"
                  height="100%"
                />
              </Suspense>
            </Surface>
          </TabPanel>

          <TabPanel id="structure" className="min-h-0 flex-1 overflow-auto">
            <StructuredDiffGrid
              versions={structureVersions}
              renderHeader={renderHeader}
              // Two fixed selectors above choose the columns; reordering them
              // here would silently disagree with the selects.
              reorderable={false}
              defaultBaseline="first"
            />
          </TabPanel>
        </Tabs>
      </div>
    </Dialog>
  );
}
