/**
 * A block's settings: what sits outside the version and is changed in place, plus the open
 * switch, which is part of the version and so goes through the draft.
 *
 * | Setting | Where it lives | Rule |
 * |---|---|---|
 * | Open | the version | through a draft; opening is a minor, closing a major |
 * | Loose-blob index | settings | only on a block whose live version is open |
 * | Applies to | settings | by scope; an entity block cannot move between defining a type and extending one (`SCHEMA-044`) |
 * | Index flags | settings | per named field, turn-on only (`SCHEMA-079`), within the type's ceiling (`SCHEMA-078`) |
 * | Write mode, versioning | settings | admin only; review needs versioning (`SCHEMA-026`) |
 * | Promotion rules | settings | editors |
 * | Display (entity and collection) | the block record | labels and type defaults |
 * | Display (segment) | the block record | the row's title field and confidence field |
 * | Display (open block) | the block record | what a card does with a key the block does not name |
 *
 * Every settings save presents the ETag the settings were read with. A 412 means someone
 * else saved first: the settings are re-read and the person is told, rather than the stale
 * edit being retried.
 *
 * An entity's identity kind is not a block setting: it is a value on each entity record,
 * set when the entity is made or promoted, so it is not offered here.
 */

import { useState } from 'react';

import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Input,
  NumberField,
  Segment,
  SegmentedGroup,
  Select,
  SelectItem,
  Spinner,
  Surface,
  Switch,
  ignoreCleared,
  toast,
} from '@/shared/components/ui/primitives';
import type { UnnamedKeys } from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';

import {
  preconditionFailure,
  schemaErrorMessage,
  useBlockConfig,
  useCreateBlockDraft,
  useReplaceBlockDraft,
  useUpdateBlockConfig,
  useUpdateSchemaBlock,
} from '../api';
import {
  MEDIA_TYPES,
  appliesToKind,
  arrayItemType,
  displaySettings,
  flagCeiling,
  invalidAppliesTo,
  parseList,
} from '../domain';
import {
  INDEX_FLAGS,
  WRITE_MODES,
  type BlockConfig,
  type BlockVersion,
  type IndexFlag,
  type SchemaBlock,
  type UpdateBlockConfigInput,
} from '../types';
import { toDraftContent, toEditable } from './draft-content';

interface SettingsPanelProps {
  block: SchemaBlock;
  live: BlockVersion | null;
  draft: BlockVersion | null;
  /** Edit settings, appliesTo, index flags, promotion rules and display. */
  canUpdate: boolean;
  /** Start or change a draft (for the open switch). */
  canDraft: boolean;
  /** Change write mode and versioning. */
  canAdmin: boolean;
}

export function SettingsPanel(props: SettingsPanelProps) {
  const { t } = useI18n(['schema', 'common']);
  const configQuery = useBlockConfig(props.block.blockId);

  if (configQuery.isLoading) return <Spinner size="sm" />;
  if (!configQuery.data) {
    return (
      <p className="text-sm text-danger" role="alert">
        {schemaErrorMessage(configQuery.error, t('SETTINGS.LOAD_ERROR'))}
      </p>
    );
  }
  // Keyed on the read, so a re-read after a 412 or a save resets every form below to it.
  return <SettingsForms key={configQuery.dataUpdatedAt} config={configQuery.data} {...props} />;
}

function SettingsForms({
  block,
  live,
  draft,
  canUpdate,
  canDraft,
  canAdmin,
  config,
}: SettingsPanelProps & { config: BlockConfig }) {
  const { t } = useI18n(['schema', 'common']);
  const update = useUpdateBlockConfig(block.blockId);

  const save = (input: UpdateBlockConfigInput, onDone?: () => void) => {
    update.mutate(input, {
      onSuccess: () => {
        toast.success(t('SETTINGS.SAVED'));
        onDone?.();
      },
      onError: (error) =>
        toast.error(
          preconditionFailure(error) === 'stale'
            ? t('SETTINGS.STALE')
            : schemaErrorMessage(error, t('SETTINGS.SAVE_FAILED'))
        ),
    });
  };

  return (
    <div className="space-y-4">
      <OpenSection block={block} live={live} draft={draft} canDraft={canDraft} />
      <LooseBlobSection
        live={live}
        config={config}
        canUpdate={canUpdate}
        isPending={update.isPending}
        onSave={save}
      />
      <AppliesToSection
        block={block}
        config={config}
        canUpdate={canUpdate}
        isPending={update.isPending}
        onSave={save}
      />
      <IndexFlagsSection
        live={live}
        config={config}
        canUpdate={canUpdate}
        isPending={update.isPending}
        onSave={save}
      />
      <GovernanceSection
        config={config}
        canUpdate={canUpdate}
        canAdmin={canAdmin}
        isPending={update.isPending}
        onSave={save}
      />
      {(block.scope === 'entity' ||
        block.scope === 'collection' ||
        Boolean((live ?? draft)?.open)) && (
        <DisplaySection block={block} live={live} draft={draft} canUpdate={canUpdate} />
      )}
    </div>
  );
}

type SaveFn = (input: UpdateBlockConfigInput, onDone?: () => void) => void;

function Section({
  title,
  hint,
  children,
}: {
  title: string;
  hint: string;
  children: React.ReactNode;
}) {
  return (
    <Surface variant="card" className="space-y-3 p-4">
      <section aria-label={title} className="space-y-3">
        <div>
          <h3 className="text-sm font-semibold text-text">{title}</h3>
          <p className="text-xs text-text-secondary">{hint}</p>
        </div>
        {children}
      </section>
    </Surface>
  );
}

function OpenSection({
  block,
  live,
  draft,
  canDraft,
}: {
  block: SchemaBlock;
  live: BlockVersion | null;
  draft: BlockVersion | null;
  canDraft: boolean;
}) {
  const { t } = useI18n(['schema', 'common']);
  const create = useCreateBlockDraft(block.blockId);
  const replace = useReplaceBlockDraft(block.blockId);
  const current = draft ?? live;
  const isOpen = Boolean(current?.open);
  const options = {
    segment: block.plane === 'segment',
    relationship: block.scope === 'relationship',
  };

  const toggle = (open: boolean) => {
    const content = {
      ...toDraftContent(toEditable(current, options), block.scope === 'representation'),
      open,
    };
    const onError = (error: unknown) =>
      toast.error(schemaErrorMessage(error, t('SETTINGS.OPEN_FAILED')));
    const onSuccess = () => toast.success(t('SETTINGS.OPEN_IN_DRAFT'));
    if (draft) replace.mutate(content, { onSuccess, onError });
    else create.mutate(content, { onSuccess, onError });
  };
  // A version needs at least one field, so there is nothing to open on an empty block yet.
  const hasFields = (current?.fields.length ?? 0) > 0;

  return (
    <Section title={t('SETTINGS.OPEN_TITLE')} hint={t('SETTINGS.OPEN_HINT')}>
      <Switch
        isSelected={isOpen}
        isDisabled={!canDraft || !hasFields || create.isPending || replace.isPending}
        onChange={toggle}
      >
        {draft ? t('SETTINGS.OPEN_SWITCH_DRAFT') : t('SETTINGS.OPEN_SWITCH_NEW_DRAFT')}
      </Switch>
      {!hasFields && <p className="text-xs text-text-secondary">{t('SETTINGS.OPEN_NO_FIELDS')}</p>}
      {isOpen && <p className="text-xs text-warning">{t('SETTINGS.CLOSE_IS_MAJOR')}</p>}
    </Section>
  );
}

function LooseBlobSection({
  live,
  config,
  canUpdate,
  isPending,
  onSave,
}: {
  live: BlockVersion | null;
  config: BlockConfig;
  canUpdate: boolean;
  isPending: boolean;
  onSave: SaveFn;
}) {
  const { t } = useI18n(['schema', 'common']);
  const liveOpen = Boolean(live?.open);
  // Turning the switch on needs an open live version (`SCHEMA-080`); turning it off is
  // always allowed.
  const disabled = !canUpdate || isPending || (!config.looseBlobIndex && !liveOpen);
  return (
    <Section title={t('SETTINGS.LOOSE_TITLE')} hint={t('SETTINGS.LOOSE_HINT')}>
      <Switch
        isSelected={config.looseBlobIndex}
        isDisabled={disabled}
        onChange={(looseBlobIndex) => onSave({ looseBlobIndex })}
      >
        {t('SETTINGS.LOOSE_SWITCH')}
      </Switch>
      {!liveOpen && !config.looseBlobIndex && (
        <p className="text-xs text-text-secondary">{t('SETTINGS.LOOSE_NEEDS_OPEN')}</p>
      )}
    </Section>
  );
}

function AppliesToSection({
  block,
  config,
  canUpdate,
  isPending,
  onSave,
}: {
  block: SchemaBlock;
  config: BlockConfig;
  canUpdate: boolean;
  isPending: boolean;
  onSave: SaveFn;
}) {
  const { t } = useI18n(['schema', 'common']);
  const kind = appliesToKind(block.scope);
  const media = new Set<string>(MEDIA_TYPES);
  const [mediaTypes, setMediaTypes] = useState<string[]>(
    config.appliesTo.filter((value) => media.has(value))
  );
  const [text, setText] = useState(
    config.appliesTo.filter((value) => kind === 'entity-types' || !media.has(value)).join(', ')
  );

  if (kind === 'none') {
    return (
      <Section title={t('SETTINGS.APPLIES_TITLE')} hint={t('BLOCKS.APPLIES_TO_NONE_HINT')}>
        {null}
      </Section>
    );
  }

  const next =
    kind === 'media'
      ? mediaTypes
      : kind === 'media-and-purpose'
        ? [...mediaTypes, ...parseList(text)]
        : parseList(text);
  const bad = invalidAppliesTo(block.scope, next);
  const changed = JSON.stringify(next) !== JSON.stringify(config.appliesTo);
  // An entity block defines a type or extends types, fixed at create (`SCHEMA-044`).
  const crossesKind = kind === 'entity-types' && next.length > 0 !== config.appliesTo.length > 0;

  return (
    <Section title={t('SETTINGS.APPLIES_TITLE')} hint={t('SETTINGS.APPLIES_HINT')}>
      {kind !== 'entity-types' && (
        <CheckboxGroup
          label={t('BLOCKS.FIELD_APPLIES_TO_MEDIA')}
          value={mediaTypes}
          onChange={setMediaTypes}
          isDisabled={!canUpdate}
        >
          <div className="grid grid-cols-3 gap-1">
            {MEDIA_TYPES.map((value) => (
              <Checkbox key={value} value={value}>
                {t(`BLOCKS.MEDIA_${value.toUpperCase()}`)}
              </Checkbox>
            ))}
          </div>
        </CheckboxGroup>
      )}
      {kind !== 'media' && (
        <Input
          label={
            kind === 'entity-types'
              ? t('BLOCKS.FIELD_APPLIES_TO_ENTITY_TYPES')
              : t('BLOCKS.FIELD_APPLIES_TO_PURPOSES')
          }
          value={text}
          isDisabled={!canUpdate}
          onChange={setText}
        />
      )}
      {kind === 'entity-types' && (
        <p className="text-xs text-text-secondary">
          {config.appliesTo.length > 0
            ? t('SETTINGS.APPLIES_EXTENSION_FIXED')
            : t('SETTINGS.APPLIES_TYPE_FIXED')}
        </p>
      )}
      {bad.length > 0 && (
        <p className="text-xs text-danger" role="alert">
          {t('BLOCKS.APPLIES_TO_INVALID', { values: bad.join(', ') })}
        </p>
      )}
      {crossesKind && (
        <p className="text-xs text-danger" role="alert">
          {t('SETTINGS.APPLIES_CROSSES_KIND')}
        </p>
      )}
      {canUpdate && (
        <div className="flex justify-end">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={!changed || bad.length > 0 || crossesKind || isPending}
            onPress={() => onSave({ appliesTo: next })}
          >
            {t('SETTINGS.SAVE_APPLIES')}
          </Button>
        </div>
      )}
    </Section>
  );
}

function IndexFlagsSection({
  live,
  config,
  canUpdate,
  isPending,
  onSave,
}: {
  live: BlockVersion | null;
  config: BlockConfig;
  canUpdate: boolean;
  isPending: boolean;
  onSave: SaveFn;
}) {
  const { t } = useI18n(['schema', 'common']);
  const [pending, setPending] = useState<Record<string, Partial<Record<IndexFlag, true>>>>({});
  const snapshot = new Map((live?.fieldSnapshot ?? []).map((field) => [field.fieldId, field]));

  if (!live) {
    return (
      <Section title={t('SETTINGS.INDEX_TITLE')} hint={t('SETTINGS.INDEX_HINT')}>
        <p className="text-xs text-text-secondary">{t('SETTINGS.INDEX_NO_LIVE')}</p>
      </Section>
    );
  }

  const count = Object.values(pending).reduce((n, flags) => n + Object.keys(flags).length, 0);

  return (
    <Section title={t('SETTINGS.INDEX_TITLE')} hint={t('SETTINGS.INDEX_HINT')}>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-text-secondary">
            <th className="py-1 font-medium">{t('SETTINGS.INDEX_FIELD')}</th>
            {INDEX_FLAGS.map((flag) => (
              <th key={flag} className="py-1 text-center font-medium">
                {t(`SETTINGS.FLAG_${flag.toUpperCase()}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {live.fields.map((reference) => {
            const field = snapshot.get(reference.fieldId);
            const ceiling = flagCeiling(
              field?.type ?? '',
              arrayItemType(field?.constraints as Record<string, unknown> | undefined)
            );
            return (
              <tr key={reference.name} className="border-t border-border">
                <td className="py-1">
                  <span className="font-mono text-xs text-text">{reference.name}</span>
                  <span className="ml-2 text-xs text-text-secondary">{field?.type}</span>
                </td>
                {INDEX_FLAGS.map((flag) => {
                  const on =
                    Boolean(field?.capabilityFloor?.[flag]) ||
                    Boolean(config.indexing[reference.name]?.[flag]);
                  const queued = Boolean(pending[reference.name]?.[flag]);
                  const reason = on
                    ? t('SETTINGS.FLAG_ON_STAYS_ON')
                    : !ceiling[flag]
                      ? t('SETTINGS.FLAG_NOT_ALLOWED', { type: field?.type ?? '' })
                      : undefined;
                  return (
                    <td key={flag} className="py-1 text-center" title={reason}>
                      <Checkbox
                        aria-label={t('SETTINGS.FLAG_FOR', {
                          flag: t(`SETTINGS.FLAG_${flag.toUpperCase()}`),
                          field: reference.name,
                        })}
                        isSelected={on || queued}
                        isDisabled={!canUpdate || on || !ceiling[flag]}
                        onChange={(value) =>
                          setPending((previous) => {
                            const flags = { ...(previous[reference.name] ?? {}) };
                            if (value) flags[flag] = true;
                            else delete flags[flag];
                            return { ...previous, [reference.name]: flags };
                          })
                        }
                      />
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="text-xs text-text-secondary">{t('SETTINGS.FLAG_TURN_ON_ONLY')}</p>
      {canUpdate && (
        <div className="flex justify-end">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={count === 0 || isPending}
            onPress={() => {
              const indexing = Object.fromEntries(
                Object.entries(pending).filter(([, flags]) => Object.keys(flags).length > 0)
              );
              onSave({ indexing }, () => setPending({}));
            }}
          >
            {t('SETTINGS.SAVE_FLAGS', { count })}
          </Button>
        </div>
      )}
    </Section>
  );
}

function GovernanceSection({
  config,
  canUpdate,
  canAdmin,
  isPending,
  onSave,
}: {
  config: BlockConfig;
  canUpdate: boolean;
  canAdmin: boolean;
  isPending: boolean;
  onSave: SaveFn;
}) {
  const { t } = useI18n(['schema', 'common']);
  const [versioning, setVersioning] = useState(config.versioningEnabled);
  const [writeMode, setWriteMode] = useState(String(config.promotionPolicy.writeMode));
  const [threshold, setThreshold] = useState(config.promotionPolicy.confidenceThreshold ?? 0);
  const [requireCompliant, setRequireCompliant] = useState(config.promotionPolicy.requireCompliant);
  const [distinct, setDistinct] = useState(config.promotionPolicy.requireDistinctPromoter);

  const contradictory = !versioning && writeMode === 'review';
  const input: UpdateBlockConfigInput = {};
  if (versioning !== config.versioningEnabled) input.versioningEnabled = versioning;
  const promotion: UpdateBlockConfigInput['promotionPolicy'] = {};
  if (writeMode !== config.promotionPolicy.writeMode) promotion.writeMode = writeMode;
  if (threshold !== config.promotionPolicy.confidenceThreshold) {
    promotion.confidenceThreshold = threshold;
  }
  if (requireCompliant !== config.promotionPolicy.requireCompliant) {
    promotion.requireCompliant = requireCompliant;
  }
  if (distinct !== config.promotionPolicy.requireDistinctPromoter) {
    promotion.requireDistinctPromoter = distinct;
  }
  if (Object.keys(promotion).length > 0) input.promotionPolicy = promotion;
  const changed = Object.keys(input).length > 0;

  return (
    <Section title={t('SETTINGS.GOVERNANCE_TITLE')} hint={t('SETTINGS.GOVERNANCE_HINT')}>
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Select
            label={t('SETTINGS.WRITE_MODE')}
            items={WRITE_MODES.map((id) => ({
              id,
              label: t(`SETTINGS.WRITE_MODE_${id.toUpperCase()}`),
            }))}
            selectedKey={writeMode}
            isDisabled={!canAdmin}
            onSelectionChange={ignoreCleared((key) => setWriteMode(String(key)))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
        <div className="pt-6">
          <Switch isSelected={versioning} isDisabled={!canAdmin} onChange={setVersioning}>
            {t('SETTINGS.VERSIONING')}
          </Switch>
        </div>
      </div>
      {!canAdmin && <p className="text-xs text-text-secondary">{t('SETTINGS.ADMIN_ONLY')}</p>}
      <div className="grid grid-cols-2 gap-3">
        <NumberField
          label={t('SETTINGS.CONFIDENCE')}
          minValue={0}
          maxValue={1}
          step={0.05}
          value={threshold}
          isDisabled={!canUpdate}
          onChange={(value) => setThreshold(Number.isFinite(value) ? value : 0)}
        />
        <div className="space-y-2 pt-6">
          <Checkbox
            isSelected={requireCompliant}
            isDisabled={!canUpdate}
            onChange={setRequireCompliant}
          >
            {t('SETTINGS.REQUIRE_COMPLIANT')}
          </Checkbox>
          <Checkbox isSelected={distinct} isDisabled={!canUpdate} onChange={setDistinct}>
            {t('SETTINGS.REQUIRE_DISTINCT')}
          </Checkbox>
        </div>
      </div>
      {contradictory && (
        <p className="text-xs text-danger" role="alert">
          {t('SETTINGS.REVIEW_NEEDS_VERSIONING')}
        </p>
      )}
      {canUpdate && (
        <div className="flex justify-end">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={!changed || contradictory || isPending}
            onPress={() => onSave(input)}
          >
            {t('SETTINGS.SAVE_GOVERNANCE')}
          </Button>
        </div>
      )}
    </Section>
  );
}

/**
 * The block record's display settings, saved with the block's ETag (no draft, no version).
 *
 * * entity and collection blocks: the plural name and the list columns;
 * * an open block: what a card does with a key the block does not name.
 *
 * What each field is FOR (the title, the confidence chip, the paragraph) is a job, picked per
 * field on the fields tab beside its display pick, not here.
 */
function DisplaySection({
  block,
  live,
  draft,
  canUpdate,
}: {
  block: SchemaBlock;
  live: BlockVersion | null;
  draft: BlockVersion | null;
  canUpdate: boolean;
}) {
  const { t } = useI18n(['schema', 'common']);
  const update = useUpdateSchemaBlock();
  const presentation = block.presentation ?? {};
  const settings = displaySettings(presentation);
  const keyed = block.scope === 'entity' || block.scope === 'collection';
  const open = Boolean((live ?? draft)?.open);
  const [plural, setPlural] = useState(presentation.plural_display_name ?? '');
  const [columns, setColumns] = useState((presentation.list_columns ?? []).join(', '));
  const [unnamedKeys, setUnnamedKeys] = useState<UnnamedKeys>(settings.unnamedKeys);
  const [error, setError] = useState<string | null>(null);
  const fail = (fallback: string) => (failure: unknown) => {
    const message =
      preconditionFailure(failure) === 'stale'
        ? t('SETTINGS.STALE')
        : schemaErrorMessage(failure, t(fallback));
    setError(message);
    toast.error(message);
  };

  const saveDisplay = () => {
    setError(null);
    update.mutate(
      {
        blockId: block.blockId,
        presentation: {
          pluralDisplayName: plural.trim() || null,
          listColumns: parseList(columns),
        },
      },
      { onSuccess: () => toast.success(t('SETTINGS.SAVED')), onError: fail('SETTINGS.SAVE_FAILED') }
    );
  };

  // The pick saves at once, like a field's pick on the fields tab; a refusal puts it back.
  const saveUnnamedKeys = (next: UnnamedKeys) => {
    const previous = unnamedKeys;
    setError(null);
    setUnnamedKeys(next);
    update.mutate(
      { blockId: block.blockId, presentation: { unnamedKeys: next } },
      {
        onSuccess: () => toast.success(t('SETTINGS.SAVED')),
        onError: (failure) => {
          setUnnamedKeys(previous);
          fail('SETTINGS.UNNAMED_KEYS_FAILED')(failure);
        },
      }
    );
  };

  return (
    <Section title={t('SETTINGS.DISPLAY_TITLE')} hint={t('SETTINGS.DISPLAY_HINT')}>
      {keyed && (
        <div className="grid grid-cols-2 gap-3">
          <Input
            label={t('SETTINGS.PLURAL_NAME')}
            value={plural}
            isDisabled={!canUpdate}
            onChange={setPlural}
          />
          <div className="col-span-2">
            <Input
              label={t('SETTINGS.LIST_COLUMNS')}
              value={columns}
              isDisabled={!canUpdate}
              onChange={setColumns}
            />
          </div>
        </div>
      )}
      {block.scope === 'entity' && (
        <p className="text-xs text-text-secondary">{t('SETTINGS.IDENTITY_KIND_NOTE')}</p>
      )}
      {keyed && canUpdate && (
        <div className="flex justify-end">
          <Button variant="secondary" size="sm" isDisabled={update.isPending} onPress={saveDisplay}>
            {t('SETTINGS.SAVE_DISPLAY')}
          </Button>
        </div>
      )}
      {open && (
        <div className="space-y-1" data-testid="unnamed-keys">
          <p className="text-sm font-medium text-text">{t('SETTINGS.UNNAMED_KEYS')}</p>
          <SegmentedGroup
            aria-label={t('SETTINGS.UNNAMED_KEYS')}
            data-testid="unnamed-keys-pick"
            value={unnamedKeys}
            isDisabled={!canUpdate || update.isPending}
            onChange={(value) => saveUnnamedKeys(value as UnnamedKeys)}
          >
            <Segment value="more" className="px-2 py-0.5 text-xs">
              {t('SETTINGS.UNNAMED_KEYS_MORE')}
            </Segment>
            <Segment value="hidden" className="px-2 py-0.5 text-xs">
              {t('SETTINGS.UNNAMED_KEYS_HIDDEN')}
            </Segment>
          </SegmentedGroup>
          <p className="text-xs text-text-secondary">{t('SETTINGS.UNNAMED_KEYS_HINT')}</p>
        </div>
      )}
      {error && (
        <p className="text-xs text-danger" role="alert" data-testid="display-settings-error">
          {error}
        </p>
      )}
    </Section>
  );
}
