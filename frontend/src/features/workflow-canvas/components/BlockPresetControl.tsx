/**
 * BlockPresetControl — the preset chip on a block.
 *
 * Shows which block preset was last applied — when every member carries the same
 * one — and opens a menu to apply another. If a member has been edited since, so
 * that applying the preset again would change something, the chip says so
 * ("Interview · edited"); undoing the edit clears it. Nothing is snapshotted: the
 * preset is re-planned against the current settings (see `presetStillHolds`).
 * For a tenant block it also offers "Save current settings as a preset…", which
 * references any node preset a member already uses instead of copying it (see
 * `presetFromCurrent`).
 *
 * Applying is ONE undo step across all members, and never touches wiring.
 */

import { useCallback, useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { SlidersHorizontal } from 'lucide-react';
import { clsx } from 'clsx';
import {
  Button,
  Dialog,
  Input,
  Menu,
  MenuItem,
  MenuSeparator,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizeBlock } from '../utils/localizedManifestText';
import { useApiError } from '@/shared/api';
import { useBlocks, useUpdateBlock, type Block } from '../api/blockHooks';
import { fetchNodePresetConfig } from '../api/presetHooks';
import { useWorkflowStore } from '../store';
import {
  planBlockPreset,
  presetFromCurrent,
  presetStillHolds,
  type PresetTarget,
} from '../utils/blockPresets';

function membersOf(blockInstanceId: string) {
  return useWorkflowStore
    .getState()
    .nodes.filter((n) => n.data.blockInstanceId === blockInstanceId);
}

function asTarget(n: ReturnType<typeof membersOf>[number]): PresetTarget & {
  sourcePreset?: { presetId: string; version?: string | null } | null;
} {
  const d = n.data as Record<string, unknown>;
  return {
    id: n.id,
    nodeType: (d.nodeId as string) ?? (d.type as string),
    memberId: d.blockMemberId as string | undefined,
    fieldValues: (d.fieldValues as Record<string, unknown>) ?? {},
    sourcePreset: d.sourcePresetId
      ? { presetId: d.sourcePresetId as string, version: (d.sourcePresetVersion as string) ?? null }
      : null,
  };
}

const fetchPreset = (nodeType: string, ref: { presetId: string; version?: string | null }) =>
  fetchNodePresetConfig(nodeType, ref);

/** The preset every member carries, or null when they disagree / none is set. */
function appliedPresetId(
  nodes: { data: Record<string, unknown> }[],
  blockInstanceId: string
): string | null {
  const ids = new Set(
    nodes
      .filter((n) => n.data.blockInstanceId === blockInstanceId)
      .map((n) => (n.data.blockPresetId as string) ?? '')
  );
  return ids.size === 1 ? [...ids][0] || null : null;
}

export function BlockPresetControl({
  blockInstanceId,
  sourceBlockId,
  readOnly = false,
  className,
}: {
  blockInstanceId: string;
  sourceBlockId: string | undefined;
  readOnly?: boolean;
  className?: string;
}) {
  const { t, currentLanguage } = useI18n('workflows');
  const { handleError } = useApiError();
  const { data: blocks } = useBlocks();
  const update = useUpdateBlock();
  const block: Block | undefined = blocks?.find((b) => b.blockId === sourceBlockId);
  // Re-render when a member's preset changes.
  const applied = useWorkflowStore((s) =>
    appliedPresetId(s.nodes as unknown as { data: Record<string, unknown> }[], blockInstanceId)
  );
  // The members' settings, as one string: changes exactly when one is edited.
  const settingsKey = useWorkflowStore((s) =>
    JSON.stringify(
      s.nodes
        .filter((n) => n.data.blockInstanceId === blockInstanceId)
        .map((n) => [n.id, n.data.fieldValues ?? {}])
    )
  );
  const queryClient = useQueryClient();
  // The verdict is stored WITH the state it was computed for, so a stale one (from
  // before the latest edit, or for another preset) is simply not used.
  const checkKey = `${applied ?? ''}|${settingsKey}`;
  const [check, setCheck] = useState<{ key: string; edited: boolean } | null>(null);
  const edited = check?.key === checkKey && check.edited;
  useEffect(() => {
    const preset = applied ? block?.presets.find((p) => p.presetId === applied) : undefined;
    if (!block || !preset) return;
    let cancelled = false;
    // Node presets are cached: a versioned one is immutable, and re-planning on
    // every edit must not refetch.
    const cachedFetch = (nodeType: string, ref: { presetId: string; version?: string | null }) =>
      queryClient.fetchQuery({
        queryKey: ['nodePresetConfig', nodeType, ref.presetId, ref.version ?? 'current'],
        queryFn: () => fetchNodePresetConfig(nodeType, ref),
        staleTime: ref.version ? Infinity : 5 * 60_000,
      });
    const targets = membersOf(blockInstanceId).map(asTarget);
    planBlockPreset(block, preset, targets, cachedFetch)
      .then((updates) => {
        if (!cancelled) setCheck({ key: checkKey, edited: !presetStillHolds(updates, targets) });
      })
      // Cannot tell (preset unreadable): say nothing rather than guess "edited".
      .catch(() => {
        if (!cancelled) setCheck({ key: checkKey, edited: false });
      });
    return () => {
      cancelled = true;
    };
  }, [applied, block, blockInstanceId, checkKey, queryClient]);
  const [savingOpen, setSavingOpen] = useState(false);
  const [name, setName] = useState('');

  const apply = useCallback(
    async (presetId: string) => {
      const preset = block?.presets.find((p) => p.presetId === presetId);
      if (!block || !preset) return;
      try {
        const updates = await planBlockPreset(
          block,
          preset,
          membersOf(blockInstanceId).map(asTarget),
          fetchPreset
        );
        // Every member carries the block preset, not only those it changes: the
        // chip shows a preset only when all members agree, so leaving one out
        // (a member the preset has no settings for) read as "No preset" — live.
        const changed = new Set(updates.map((u) => u.id));
        useWorkflowStore.getState().actions.updateNodesData([
          ...membersOf(blockInstanceId)
            .filter((n) => !changed.has(n.id))
            .map((n) => ({ id: n.id, data: { blockPresetId: preset.presetId } })),
          ...updates.map((u) => ({
            id: u.id,
            data: {
              fieldValues: u.fieldValues,
              blockPresetId: preset.presetId,
              ...(u.sourcePreset
                ? {
                    sourcePresetId: u.sourcePreset.presetId,
                    sourcePresetVersion: u.sourcePreset.version,
                    sourcePresetOrigin: u.sourcePreset.origin,
                  }
                : {}),
            },
          })),
        ]);
        toast.success(
          t('BLOCKS.PRESET_APPLIED', {
            name: localizeBlock(block, currentLanguage).presets.find((p) => p.presetId === presetId)
              ?.name,
            count: updates.length,
          })
        );
      } catch (error) {
        handleError(error);
      }
    },
    [block, blockInstanceId, currentLanguage, handleError, t]
  );

  const saveCurrent = useCallback(async () => {
    if (!block || !name.trim()) return;
    const presetId =
      name
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-|-$/g, '')
        .slice(0, 48) || 'preset';
    try {
      const preset = await presetFromCurrent(
        block,
        { presetId, name: name.trim() },
        membersOf(blockInstanceId).map(asTarget),
        fetchPreset
      );
      await update.mutateAsync({
        blockId: block.blockId,
        body: {
          presets: [...block.presets.filter((p) => p.presetId !== presetId), preset],
          expectedRevision: block.revision,
        },
      });
      useWorkflowStore
        .getState()
        .actions.updateNodesData(
          membersOf(blockInstanceId).map((n) => ({ id: n.id, data: { blockPresetId: presetId } }))
        );
      toast.success(t('BLOCKS.PRESET_SAVED', { name: preset.name }));
      setSavingOpen(false);
      setName('');
    } catch (error) {
      handleError(error);
    }
  }, [block, blockInstanceId, name, update, handleError, t]);

  if (!block) return null;
  // Names in the reader's language; applying and saving use `block` itself.
  const shown = localizeBlock(block, currentLanguage);
  const canSave = !readOnly && block.origin === 'tenant';
  if (block.presets.length === 0 && !canSave) return null;
  const appliedName = applied
    ? (shown.presets.find((p) => p.presetId === applied)?.name ?? t('BLOCKS.PRESET_CUSTOM'))
    : null;
  const label = !appliedName
    ? t('BLOCKS.PRESET_NONE')
    : edited
      ? t('BLOCKS.PRESET_EDITED', { name: appliedName })
      : appliedName;

  return (
    <>
      <span
        className={clsx('nodrag nopan inline-flex', className)}
        style={{ pointerEvents: 'auto' }}
      >
        <Menu
          aria-label={t('BLOCKS.PRESET_MENU', { name: shown.name })}
          placement="bottom start"
          onAction={(key) => {
            if (key === '__save') setSavingOpen(true);
            else void apply(String(key));
          }}
          menuChildren={
            <>
              {shown.presets.map((p) => (
                <MenuItem key={p.presetId} id={p.presetId} isDisabled={readOnly}>
                  <span className="flex flex-col">
                    <span>{p.name}</span>
                    {p.description && (
                      <span className="max-w-64 text-[11px] leading-snug text-text-secondary">
                        {p.description}
                      </span>
                    )}
                  </span>
                </MenuItem>
              ))}
              {canSave && (
                <>
                  {block.presets.length > 0 && <MenuSeparator />}
                  <MenuItem id="__save">{t('BLOCKS.PRESET_SAVE_CURRENT')}</MenuItem>
                </>
              )}
            </>
          }
        >
          {/* The primitive Button, not a <button>: React Aria's MenuTrigger only
              opens for a pressable it can wire (aria-haspopup, press events). A
              plain button rendered, looked right, and opened nothing — seen live. */}
          <Button
            variant="ghost"
            size="sm"
            aria-label={t('BLOCKS.PRESET_MENU', { name: shown.name })}
            className="!h-auto !min-h-0 inline-flex items-center gap-1 rounded-full border border-[var(--color-secondary)]/50 bg-surface-overlay !px-2 !py-0.5 text-[10px] text-text-secondary hover:text-text"
          >
            <SlidersHorizontal className="h-3 w-3" aria-hidden />
            {label}
          </Button>
        </Menu>
      </span>

      {savingOpen && (
        <Dialog
          isOpen
          onClose={() => setSavingOpen(false)}
          size="sm"
          aria-label={t('BLOCKS.PRESET_SAVE_TITLE')}
        >
          <div className="flex flex-col gap-3">
            <h2 className="text-lg font-semibold text-text">{t('BLOCKS.PRESET_SAVE_TITLE')}</h2>
            <p className="text-sm text-text-secondary">{t('BLOCKS.PRESET_SAVE_DESCRIPTION')}</p>
            <Input label={t('BLOCKS.NAME')} value={name} onChange={setName} autoFocus isRequired />
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={() => setSavingOpen(false)}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button
                variant="primary"
                onPress={saveCurrent}
                isDisabled={!name.trim() || update.isPending}
              >
                {t('BLOCKS.PRESET_SAVE')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}
    </>
  );
}
