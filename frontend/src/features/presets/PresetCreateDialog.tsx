/**
 * PresetCreateDialog — author a preset from scratch.
 *
 * Until now a preset could only be born on the canvas, from a node instance
 * someone had already configured ("Save as preset"). That made the library a
 * read-mostly surface: its own empty state told you to go somewhere else. This is
 * the missing path.
 *
 * The node and node-version pickers come first and gate the rest, because the
 * configuration form cannot exist before them — the schema IS the node version's.
 * Picking a version explicitly (rather than always using the latest) matters for
 * the same reason presets carry `targetNodeVersion`: a preset authored against the
 * latest node would be invisible to every pipeline still on an older one.
 */

import { useMemo, useState } from 'react';
import {
  Button,
  Checkbox,
  Dialog,
  Input,
  Select,
  SelectItem,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useNodes, useNodeVersions } from '@/features/workflow-canvas/api/nodeHooks';
import { useCreatePreset } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { PresetConfigEditor } from './PresetConfigEditor';

export interface PresetCreateDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Pre-select a node (e.g. when the library is filtered to one). */
  initialNodeId?: string;
  /** Platform admins may author into the shared catalog. */
  canAuthorPlatform?: boolean;
  onCreated?: (preset: NodePreset) => void;
}

export function PresetCreateDialog({
  isOpen,
  onClose,
  initialNodeId,
  canAuthorPlatform = false,
  onCreated,
}: PresetCreateDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const createPreset = useCreatePreset();

  const [nodeId, setNodeId] = useState<string | null>(initialNodeId ?? null);
  const [version, setVersion] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [tags, setTags] = useState('');
  const [partial, setPartial] = useState(false);
  const [scope, setScope] = useState<'tenant' | 'platform'>('tenant');
  const [configuration, setConfiguration] = useState<Record<string, unknown>>({});
  const [configValid, setConfigValid] = useState(true);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const { data: nodes } = useNodes();
  const { data: versions } = useNodeVersions(nodeId ?? '');

  // DERIVED, not stored via an effect: the newest version is the default until the
  // user picks one. Mirroring it into state in a `useEffect` would set state during
  // render-commit and cascade a second render on every version load.
  const effectiveVersion = version ?? versions?.[0]?.version ?? null;

  // Changing the node invalidates both the version and the configuration: the new
  // node's schema shares no fields with the old one, so carrying values across
  // would submit a config the target node cannot validate.
  const handleNodeChange = (next: string | null) => {
    setNodeId(next);
    setVersion(null);
    setConfiguration({});
    setFieldErrors({});
  };

  const nodeItems = useMemo(() => nodes ?? [], [nodes]);

  const canSubmit =
    Boolean(nodeId) &&
    Boolean(effectiveVersion) &&
    name.trim().length > 0 &&
    configValid &&
    !createPreset.isPending;

  const handleSubmit = async () => {
    if (!nodeId || !effectiveVersion) return;
    setFieldErrors({});
    setFormError(null);

    try {
      const preset = await createPreset.mutateAsync({
        nodeId,
        name: name.trim(),
        description: description.trim(),
        // `nodeVersionRange` is deliberately omitted: the API derives `^{target}`,
        // which is the right default and the only one a UI should offer by default.
        // Widening it is an explicit act, done from the edit dialog.
        targetNodeVersion: effectiveVersion,
        configuration,
        partial,
        tags: tags
          .split(',')
          .map((tag) => tag.trim())
          .filter(Boolean),
        ...(scope === 'platform' ? { scope: 'platform' as const } : {}),
      });

      logger.info('[PresetCreateDialog] Preset created', { nodeId, presetId: preset.presetId });
      toast.success(t('PRESETS.MANAGEMENT.CREATE_SUCCESS', { name: preset.name }));
      onCreated?.(preset);
      onClose();
    } catch (error) {
      logger.warn('[PresetCreateDialog] Create failed', { nodeId, error });
      if (ApiError.isApiError(error)) {
        // 422 configSchema validation → field-level errors, same contract the
        // canvas "Save as preset" dialog reads.
        const details = error.details;
        if (Array.isArray(details)) {
          const mapped: Record<string, string> = {};
          for (const detail of details as Array<{ field?: string; message?: string }>) {
            if (detail.field && detail.message) mapped[detail.field] = detail.message;
          }
          if (Object.keys(mapped).length > 0) {
            setFieldErrors(mapped);
            setFormError(t('PRESETS.SAVE_AS.VALIDATION_ERROR'));
            return;
          }
        }
        setFormError(error.message);
        return;
      }
      setFormError(t('PRESETS.SAVE_AS.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      aria-label={t('PRESETS.MANAGEMENT.CREATE_TITLE')}
    >
      <div className="flex max-h-[80vh] flex-col gap-4 overflow-y-auto">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">
            {t('PRESETS.MANAGEMENT.CREATE_TITLE')}
          </h2>
          <p className="mt-1 text-sm text-text-secondary">
            {t('PRESETS.MANAGEMENT.CREATE_DESCRIPTION')}
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <Select
            aria-label={t('PRESETS.MANAGEMENT.SELECT_NODE')}
            label={t('PRESETS.MANAGEMENT.SELECT_NODE')}
            items={nodeItems}
            selectedKey={nodeId}
            placeholder={t('PRESETS.MANAGEMENT.SELECT_NODE_HINT')}
            onSelectionChange={(key) => handleNodeChange(key === null ? null : String(key))}
          >
            {(node) => (
              <SelectItem key={node.nodeId} id={node.nodeId} textValue={node.title}>
                {node.title}
              </SelectItem>
            )}
          </Select>

          <Select
            aria-label={t('PRESETS.MANAGEMENT.SELECT_VERSION')}
            label={t('PRESETS.MANAGEMENT.SELECT_VERSION')}
            items={versions ?? []}
            selectedKey={effectiveVersion}
            placeholder={t('PRESETS.MANAGEMENT.SELECT_VERSION_HINT')}
            isDisabled={!nodeId}
            onSelectionChange={(key) => setVersion(key === null ? null : String(key))}
          >
            {(item) => (
              <SelectItem key={item.version} id={item.version} textValue={item.version}>
                {item.version}
              </SelectItem>
            )}
          </Select>
        </div>

        <Input
          label={t('PRESETS.SAVE_AS.NAME_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.NAME_PLACEHOLDER')}
          value={name}
          onChange={setName}
          isRequired
          maxLength={100}
        />
        <TextArea
          label={t('PRESETS.SAVE_AS.DESCRIPTION_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
          rows={2}
        />
        <Input
          label={t('PRESETS.SAVE_AS.TAGS_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.TAGS_PLACEHOLDER')}
          value={tags}
          onChange={setTags}
        />

        <div className="flex flex-col gap-1">
          <Checkbox isSelected={partial} onChange={setPartial}>
            {t('PRESETS.SAVE_AS.PARTIAL_LABEL')}
          </Checkbox>
          <p className="pl-6 text-xs text-text-secondary">{t('PRESETS.SAVE_AS.PARTIAL_HINT')}</p>
        </div>

        {canAuthorPlatform && (
          <div className="flex flex-col gap-1">
            <Checkbox
              isSelected={scope === 'platform'}
              onChange={(selected) => setScope(selected ? 'platform' : 'tenant')}
            >
              {t('PRESETS.MANAGEMENT.CREATE_AS_PLATFORM')}
            </Checkbox>
            {/* Worth spelling out: a platform preset is immutable and cross-tenant,
                so this choice cannot be undone by editing afterwards. */}
            <p className="pl-6 text-xs text-text-secondary">
              {t('PRESETS.MANAGEMENT.CREATE_AS_PLATFORM_HINT')}
            </p>
          </div>
        )}

        {nodeId && effectiveVersion ? (
          <PresetConfigEditor
            nodeId={nodeId}
            targetNodeVersion={effectiveVersion}
            value={configuration}
            onChange={setConfiguration}
            onValidityChange={setConfigValid}
          />
        ) : (
          <p className="text-sm text-text-secondary" data-testid="preset-create-pick-node-first">
            {t('PRESETS.MANAGEMENT.CREATE_PICK_NODE_FIRST')}
          </p>
        )}

        {Object.keys(fieldErrors).length > 0 && (
          <ul className="list-disc pl-5 text-sm text-danger" role="alert">
            {Object.entries(fieldErrors).map(([field, message]) => (
              <li key={field}>
                <span className="font-mono">{field}</span>: {message}
              </li>
            ))}
          </ul>
        )}
        {formError && Object.keys(fieldErrors).length === 0 && (
          <p className="text-sm text-danger" role="alert">
            {formError}
          </p>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={createPreset.isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="primary" onPress={() => void handleSubmit()} isDisabled={!canSubmit}>
            {t('PRESETS.MANAGEMENT.CREATE_SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default PresetCreateDialog;
