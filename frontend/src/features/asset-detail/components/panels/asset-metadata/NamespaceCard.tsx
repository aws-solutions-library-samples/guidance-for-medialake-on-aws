/**
 * NamespaceCard — one collapsible card per metadata namespace.
 *
 * Values grid from the mirror, drawn in the block's display order. The block's
 * display settings put some fields (and any key it does not name) behind a
 * "＋N more fields" pill, bottom-LEFT, which expands them, and keep hidden fields off the card
 * altogether. Fields become capability-aware: an
 * effective-editable field reveals a hover ✎ and swaps to a click-to-edit
 * input (Enter/blur → single-namespace PATCH; field-level spinner; inline 422
 * error; 403 grant message). A whole namespace with no editable field renders
 * read-only with an explanatory tooltip. ⚠ candidate banner with Review→promote
 * (1.4); a save that lands as candidate toasts "saved as candidate". ✦/named
 * provenance line; `⧉ N versions` pill bottom-RIGHT opens the history slide-over.
 */

import { memo, useState, type FormEvent } from 'react';
import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  History,
  Lock,
  Pencil,
  Sparkles,
  TriangleAlert,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { useDisclosureCommand, type DisclosureCommand } from '@/shared/components/panel';
import { humanizeFieldLabel } from '@/shared/utils';
import type { FieldFormat } from '@/shared/utils/fieldValue';
import { logger } from '@/utils/logger';
import {
  usePromoteMetadataVersion,
  useUpdateNamespaceField,
  type MetadataNamespaceEntry,
} from '../../../api/metadata';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { useWorkflowWriter } from '../../../api/writer-label';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  useNamespaceFieldNames,
  useNamespaceGovernance,
  type FieldLabel,
  type NamespaceCatalogEntry,
} from '../../../api/namespace-catalog';
import {
  displayOrder,
  editableValue,
  formatValue,
  provenanceLine,
  showOfFrom,
  splitForDisplay,
  type FieldDisplayEntry,
} from './metadata-model';
import {
  fieldErrorMessage,
  forbiddenMessage,
  isForbidden,
  landedAsCandidate,
} from './metadata-edit-model';

function fieldDisplayLabel(fieldKey: string, label?: FieldLabel): string {
  return label?.displayName || humanizeFieldLabel(fieldKey) || fieldKey;
}

function CopyValueButton({ value, field }: { value: string; field: string }) {
  const { t } = useI18n(['assets']);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch (error) {
      logger.warn('[NamespaceCard] clipboard write failed', { error, field });
      toast.error(t('DETAIL.SHELL.METADATA.COPY_FAILED'));
    }
  };

  return (
    <button
      type="button"
      onClick={() => void copy()}
      aria-label={t('DETAIL.SHELL.METADATA.COPY_FIELD', { field })}
      className={clsx(
        'flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-md text-text-tertiary',
        'hover:bg-surface hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
    >
      {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
    </button>
  );
}

export interface NamespaceCardProps {
  assetId: string;
  entry: MetadataNamespaceEntry;
  values: Record<string, unknown>;
  /**
   * Governed namespace record, when the namespace has one: supplies the display
   * name to title the card with and the write mode that explains whether a save
   * lands live or is parked for review. Absent for ad-hoc namespaces (and for a
   * caller without `schemas:read`), in which case the machine key is the title.
   */
  catalog?: NamespaceCatalogEntry;
  /** Collapse-all / expand-all command from the section toolbar. */
  disclosure?: DisclosureCommand | null;
  /**
   * Open the version-history slide-over for this namespace. `version` is the one
   * to bring into view with its provenance expanded; omitted, the panel opens on
   * the production version.
   */
  onOpenHistory?: (namespace: string, version?: number) => void;
}

/**
 * One value row: read-only text with an optional hover ✎ that swaps to a
 * single-field editor. Save runs the caller's `onSave` and reflects a
 * field-level error/spinner locally.
 */
function ValueField({
  fieldKey,
  label,
  format,
  value,
  canEdit,
  onSave,
}: {
  fieldKey: string;
  /** The field's declared display name and unit, when its block declares one. */
  label?: FieldLabel;
  /** The field's catalog type and unit: what the value is formatted from. */
  format?: FieldFormat;
  value: unknown;
  canEdit: boolean;
  onSave: (next: string) => Promise<{ error: string | null }>;
}) {
  const { t } = useI18n(['assets']);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const display = formatValue(value, format);
  // Editing works on the verbatim value, not the formatted one — see
  // `editableValue`. Sharing one string would save `8 Mbps` over `8000000`.
  const editable = editableValue(value);

  const beginEdit = () => {
    setDraft(editable);
    setError(null);
    setEditing(true);
  };

  const commit = async () => {
    if (saving) return;
    if (draft === editable) {
      setEditing(false);
      return;
    }
    setSaving(true);
    const { error: saveError } = await onSave(draft);
    setSaving(false);
    if (saveError) {
      setError(saveError);
      return; // keep the editor open so the inline error is visible
    }
    setError(null);
    setEditing(false);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void commit();
  };

  return (
    <div className="flex min-w-0 flex-col">
      {/* A governed field shows the name its block DECLARES (and its unit), with the
          machine key on hover. Anything the block does not declare is a user key and
          renders verbatim — never re-cased (house rule). */}
      <dt className="truncate text-[10px] font-semibold text-text-tertiary" title={fieldKey}>
        {fieldDisplayLabel(fieldKey, label)}
        {label?.unit ? <span className="font-normal"> ({label.unit})</span> : null}
      </dt>
      {!editing && (
        <dd className="group/field flex items-start gap-1.5 text-[11px] text-text-secondary">
          <span className="min-w-0 truncate" title={display}>
            {display}
          </span>
          {canEdit && (
            <button
              type="button"
              onClick={beginEdit}
              aria-label={t('DETAIL.SHELL.METADATA.EDIT_FIELD', { field: fieldKey })}
              className={clsx(
                'flex h-7 w-7 flex-shrink-0 items-center justify-center text-text-tertiary opacity-0 transition-opacity duration-150',
                'group-hover/field:opacity-100 focus-visible:opacity-100',
                'hover:bg-surface hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-md'
              )}
            >
              <Pencil size={13} aria-hidden="true" />
            </button>
          )}
        </dd>
      )}
      {editing && (
        <dd className="mt-0.5">
          <form onSubmit={submit} className="flex flex-col gap-1">
            <span className="flex items-center gap-1">
              <input
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onBlur={() => void commit()}
                autoFocus
                disabled={saving}
                aria-label={t('DETAIL.SHELL.METADATA.EDIT_FIELD', { field: fieldKey })}
                aria-invalid={error ? true : undefined}
                className={clsx(
                  'w-full rounded-lg border bg-surface px-2 py-1 text-[11px] text-text',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  error ? 'border-danger' : 'border-border'
                )}
              />
              {saving && <Spinner size="sm" aria-hidden="true" />}
            </span>
            {error && (
              <span
                className="text-[10px] text-danger"
                role="alert"
                data-testid={`field-error-${fieldKey}`}
              >
                {error}
              </span>
            )}
          </form>
        </dd>
      )}
    </div>
  );
}

/**
 * One line naming who wrote the card's values: "✨ Ingest video · v3 · Production".
 *
 * A button into the version history when there is one, opening it on this
 * version with its provenance expanded. Plain text otherwise, so a namespace
 * with no recorded versions does not offer a dead control.
 */
function AttributionLine({
  system,
  author,
  version,
  stateLabel,
  onOpen,
  'data-testid': testId,
}: {
  system: boolean;
  author: string;
  version: number | null | undefined;
  stateLabel: string | null;
  onOpen?: () => void;
  'data-testid'?: string;
}) {
  const { t } = useI18n(['assets']);
  if (!author && version == null) return null;
  const content = (
    <>
      {system && <Sparkles size={10} aria-hidden="true" className="shrink-0 text-secondary" />}
      {author && (
        <span className="min-w-0 truncate font-semibold text-text-secondary">{author}</span>
      )}
      {version != null && (
        <span className="shrink-0 whitespace-nowrap font-mono">
          {author && '· '}
          {t('DETAIL.SHELL.METADATA.VERSION_LABEL', { version })}
        </span>
      )}
      {stateLabel && <span className="shrink-0 whitespace-nowrap">· {stateLabel}</span>}
    </>
  );
  const base = 'mt-2 flex w-full min-w-0 items-center gap-1.5 text-[10px] text-text-tertiary';
  if (!onOpen) {
    return (
      <p className={base} data-testid={testId}>
        {content}
      </p>
    );
  }
  return (
    <button
      type="button"
      onClick={onOpen}
      title={t('DETAIL.SHELL.METADATA.PROVENANCE_LINE_HINT')}
      className={clsx(
        base,
        'group rounded-sm text-left transition-colors duration-150 hover:text-text-secondary',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
      data-testid={testId}
    >
      {content}
      <ChevronRight
        size={10}
        aria-hidden="true"
        className="ml-auto shrink-0 opacity-60 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:opacity-100"
      />
    </button>
  );
}

const NO_FIELD_DISPLAY: readonly FieldDisplayEntry[] = [];

export const NamespaceCard = memo(function NamespaceCard({
  assetId,
  entry,
  values,
  catalog,
  disclosure = null,
  onOpenHistory,
}: NamespaceCardProps) {
  const { t } = useI18n(['assets']);
  const { isOpen: open, toggle: toggleOpen } = useDisclosureCommand(disclosure, true);
  const [showAll, setShowAll] = useState(false);

  const promote = usePromoteMetadataVersion(assetId);
  const updateField = useUpdateNamespaceField(assetId);
  const { isFieldEditable, canWriteNamespace } = useEffectiveEditability();
  const { labels: fieldLabels, formats, versionNames } = useNamespaceFieldNames(catalog);
  const { can } = usePermission();

  // Governed display name where the namespace has a record; machine key otherwise.
  const title = catalog?.displayName?.trim() || entry.namespace;
  // Write mode is a per-block read: a block's promotion policy is a separate config record, so
  // the tenant-wide list cannot carry it. Only namespaces with a card ask, which is a handful.
  // The config route takes the block's dotted namespace; a ref-bound write is keyed by the
  // block id, so ask with the catalog's namespace when it has one.
  const { data: governance } = useNamespaceGovernance(
    catalog ? catalog.namespace || entry.namespace : ''
  );

  // Friendly attribution: resolve the producing execution to its pipeline name
  // so a pipeline write reads as "Ingest video" instead of "run #1a2b3c4d".
  const writer = useWorkflowWriter({
    executionId: entry.provenance?.executionId,
    createdByRunId: entry.provenance?.createdByRunId,
  });
  const pipelineName = writer.pipelineName;
  const { resolveUser } = useUserLabels();
  const prov = provenanceLine(entry, {
    pipelineName,
    runFallbackLabel: (ref) => t('DETAIL.SHELL.METADATA.WRITTEN_BY_RUN', { ref }),
    resolveUser,
  });
  // The version the card's values come from, and whether it is live or held.
  // Its full provenance lives on that version's row in the history panel.
  const provenanceVersion = entry.provenance?.version ?? entry.activeVersion;
  const provenanceState = entry.provenance?.state;
  const provenanceStateLabel = provenanceState
    ? t(
        provenanceState === 'production'
          ? 'DETAIL.SHELL.METADATA.PROVENANCE_STATE_PRODUCTION'
          : 'DETAIL.SHELL.METADATA.PROVENANCE_STATE_CANDIDATE'
      )
    : null;

  // The block decides which fields show and in what order (its display settings), never
  // the card: shown rows first, folded and loose keys behind the pill.
  const fieldDisplay = catalog?.fieldDisplay ?? NO_FIELD_DISPLAY;
  const order = displayOrder(versionNames, fieldDisplay);
  const { shown, more } = splitForDisplay(
    values,
    order,
    showOfFrom(fieldDisplay),
    catalog?.unnamedKeys ?? 'more'
  );
  const fields = Object.entries(values);
  const hiddenCount = showAll ? 0 : more.length;

  // Whole-card read-only: the caller holds no write grant on THIS namespace
  // (per-namespace, honest — not a coarse scope-wide signal).
  const namespaceWritable = canWriteNamespace(entry.namespace);

  // Deny-by-default is only usable if the reader learns WHICH grant is missing.
  const readOnlyHint = t('DETAIL.SHELL.METADATA.READ_ONLY_GRANT_TOOLTIP', {
    namespace: title,
    grant: `metadata_grants: write · ${entry.namespace}`,
  });
  // An operator who can edit permission sets gets a way there from the failure.
  const canManageGrants = can('update', 'Permission');

  const handlePromote = () => {
    if (entry.candidateVersion == null) return;
    promote.mutate(
      { namespace: entry.namespace, version: entry.candidateVersion },
      {
        onSuccess: (data) => {
          toast.success(t('DETAIL.SHELL.METADATA.PROMOTED_TOAST', { version: data?.version }));
        },
        onError: (error) => {
          logger.error('[NamespaceCard] promote failed', { error });
          toast.error(t('DETAIL.SHELL.METADATA.PROMOTE_FAILED'));
        },
      }
    );
  };

  /**
   * Save one field. Resolves `{ error }` so the inline editor can render a
   * field-level 422 message or a 403 grant message without closing. On success
   * a candidate outcome toasts "saved as candidate — pending review".
   */
  const saveField = async (field: string, next: string): Promise<{ error: string | null }> => {
    try {
      const data = await updateField.mutateAsync({
        namespace: entry.namespace,
        field,
        value: next,
      });
      if (landedAsCandidate(data.results, entry.namespace)) {
        toast.success(t('DETAIL.SHELL.METADATA.SAVED_CANDIDATE_TOAST'));
      } else {
        toast.success(t('DETAIL.SHELL.METADATA.SAVED_TOAST'));
      }
      return { error: null };
    } catch (error) {
      const inline = fieldErrorMessage(error, entry.namespace, field);
      if (inline) return { error: inline };
      if (isForbidden(error)) {
        const message = forbiddenMessage(error, t('DETAIL.SHELL.METADATA.FORBIDDEN'));
        toast.error(message);
        return { error: message };
      }
      logger.error('[NamespaceCard] field save failed', { error });
      const message = t('DETAIL.SHELL.METADATA.SAVE_FAILED');
      toast.error(message);
      return { error: message };
    }
  };

  return (
    <section
      className="relative rounded-xl border border-border bg-surface/60 px-3 pb-4 pt-2.5"
      aria-label={entry.namespace}
      data-testid={`namespace-card-${entry.namespace}`}
    >
      {/* Header — chevron = disclosure */}
      <button
        type="button"
        onClick={toggleOpen}
        aria-expanded={open}
        className={clsx(
          'flex w-full items-center gap-2 text-left',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
        )}
      >
        {/* Title = governed display name where there is one; the machine key
            stays visible next to it because it is what the API and pipelines
            use. */}
        <span className="truncate text-sm font-bold text-text">{title}</span>
        {title !== entry.namespace && (
          <span className="truncate font-mono text-[10px] text-text-tertiary">
            {entry.namespace}
          </span>
        )}
        {/* `review` write mode is why a save can land as a candidate instead of
            going live — name it up front rather than after the fact. */}
        {governance?.writeMode === 'review' && (
          <span
            title={t('DETAIL.SHELL.METADATA.WRITE_MODE_REVIEW_HINT')}
            data-testid={`namespace-write-mode-${entry.namespace}`}
            className={clsx(
              'flex-shrink-0 rounded-full border border-warning/40 bg-warning/10',
              'px-1.5 text-[9px] font-bold uppercase tracking-wide text-warning'
            )}
          >
            {t('DETAIL.SHELL.METADATA.WRITE_MODE_REVIEW')}
          </span>
        )}
        {/* Read-only for lack of a grant: name the exact missing grant instead
            of a generic "no access", so the reader can ask for the right thing. */}
        {!namespaceWritable && (
          <span
            title={readOnlyHint}
            aria-label={readOnlyHint}
            data-testid={`namespace-readonly-${entry.namespace}`}
            className="flex-shrink-0 text-text-tertiary"
          >
            <Lock size={11} aria-hidden="true" />
          </span>
        )}
        {entry.activeVersion != null && (
          <span
            className={clsx(
              'inline-flex items-center rounded-full border border-success/40 bg-success/10',
              'px-1.5 py-0.5 text-[9px] font-bold text-success whitespace-nowrap'
            )}
          >
            {t('DETAIL.SHELL.METADATA.ACTIVE_CHIP', { version: entry.activeVersion })}
          </span>
        )}
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={clsx(
            'ml-auto flex-shrink-0 text-text-tertiary transition-transform duration-150',
            !open && '-rotate-90'
          )}
        />
      </button>

      {open && (
        <>
          {/* Grants are only actionable if you can reach them — an operator who
              administers permission sets gets the route from the dead end. */}
          {!namespaceWritable && canManageGrants && (
            <p className="mt-1.5 text-[10px] text-text-tertiary">
              <Link
                to="/settings/permissions"
                className="text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
                data-testid={`namespace-manage-grants-${entry.namespace}`}
              >
                {t('DETAIL.SHELL.METADATA.MANAGE_GRANTS')}
              </Link>
            </p>
          )}
          {fields.length === 0 && (
            <p className="mt-2 text-[11px] text-text-tertiary">
              {t('DETAIL.SHELL.METADATA.NO_VALUES')}
            </p>
          )}
          {shown.length > 0 && (
            <dl className="mt-2 grid grid-cols-1 gap-x-4 gap-y-1.5">
              {shown.map(([key, value]) => (
                <ValueField
                  key={key}
                  fieldKey={key}
                  label={fieldLabels.get(key)}
                  format={formats.get(key)}
                  value={value}
                  canEdit={isFieldEditable('asset', entry.namespace, key)}
                  onSave={(next) => saveField(key, next)}
                />
              ))}
            </dl>
          )}
          {showAll && more.length > 0 && (
            <dl
              className="mt-2 grid grid-cols-1 gap-x-4 gap-y-1.5 border-t border-border/60 pt-2"
              data-testid={`namespace-more-${entry.namespace}`}
            >
              {more.map(([key, value]) => (
                <div key={key} className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <ValueField
                      fieldKey={key}
                      label={fieldLabels.get(key)}
                      format={formats.get(key)}
                      value={value}
                      canEdit={isFieldEditable('asset', entry.namespace, key)}
                      onSave={(next) => saveField(key, next)}
                    />
                  </div>
                  {formatValue(value, formats.get(key)) !== '—' && (
                    <CopyValueButton value={editableValue(value)} field={key} />
                  )}
                </div>
              ))}
            </dl>
          )}

          {/* ⚠ Candidate banner — never replaces the active value */}
          {entry.candidateVersion != null && (
            <div
              className={clsx(
                'mt-2 flex items-center gap-2 rounded-lg border border-warning/40 bg-warning/10',
                'px-2.5 py-1.5 text-[11px] font-semibold text-warning'
              )}
              data-testid="candidate-banner"
            >
              <TriangleAlert size={12} aria-hidden="true" />
              {t('DETAIL.SHELL.METADATA.CANDIDATE_BANNER', { version: entry.candidateVersion })}
              <Button
                variant="ghost"
                size="sm"
                isDisabled={promote.isPending}
                onPress={handlePromote}
                className="ml-auto h-6 min-w-0 px-2 text-[10px]"
              >
                {t('DETAIL.SHELL.METADATA.REVIEW')}
              </Button>
            </div>
          )}

          {/* Who wrote these values, on one quiet line. The full provenance and
              lineage of this version (and every other) is on its row in the
              version history, so the line opens the history at this version. */}
          {prov && (
            <AttributionLine
              system={prov.system}
              author={prov.author}
              version={provenanceVersion}
              stateLabel={provenanceStateLabel}
              onOpen={
                entry.versionCount > 0
                  ? () => onOpenHistory?.(entry.namespace, provenanceVersion ?? undefined)
                  : undefined
              }
              data-testid={`provenance-line-${entry.namespace}`}
            />
          )}

          {/* Pill standard: more fields bottom-LEFT */}
          {hiddenCount > 0 && (
            <button
              type="button"
              onClick={() => setShowAll(true)}
              className={clsx(
                'absolute -bottom-2.5 left-2.5 rounded-full border border-border bg-surface-raised-bg',
                'px-2 py-0.5 text-[9px] font-extrabold text-text',
                'transition-colors duration-150 hover:border-primary/60 hover:text-primary',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            >
              {t('DETAIL.SHELL.METADATA.MORE_FIELDS_PILL', { count: hiddenCount })}
            </button>
          )}
          {/* versions bottom-RIGHT — absent when no version data (honest). Opens
              the history slide-over. */}
          {entry.versionCount > 0 && (
            <button
              type="button"
              onClick={() => onOpenHistory?.(entry.namespace)}
              data-testid={`versions-pill-${entry.namespace}`}
              className={clsx(
                'absolute -bottom-2.5 right-2.5 rounded-full border border-border bg-surface-raised-bg',
                'px-2 py-0.5 text-[9px] font-extrabold text-text',
                'transition-colors duration-150 hover:border-primary/60 hover:text-primary',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            >
              <span className="inline-flex items-center gap-1">
                <History size={9} aria-hidden="true" />
                {t('DETAIL.SHELL.METADATA.VERSIONS_PILL', { count: entry.versionCount })}
              </span>
            </button>
          )}
        </>
      )}
    </section>
  );
});
