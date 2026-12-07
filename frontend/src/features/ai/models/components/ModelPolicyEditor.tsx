/**
 * ModelPolicyEditor — the tenant's model access policy.
 *
 * This is where an administrator decides which models users and workflows may
 * reach. The backend enforces the result on every invocation path (see
 * `backend/src/models/domain/policy-checker.ts`); this component only edits the
 * policy document that enforcement reads.
 *
 * Shape of the decision:
 *  - `open`      — every synced model is reachable.
 *  - `allowlist` — ONLY models matching `allowedModels` patterns are reachable.
 *  - `blocklist` — every model EXCEPT those matching `blockedModels` is reachable.
 *
 * Patterns are `{provider}/{modelId}` with `*` wildcards. Two ways to add one:
 * pick a concrete model from the synced catalog (the same `/models/selectable`
 * union the workflow pickers read, so what is approved here is exactly what a
 * builder will be offered), or type a glob such as `bedrock/anthropic.claude-*`.
 *
 * Training-eligible models are a separate axis, deliberately not a pattern: the
 * backend refuses them unless `allowTrainingEligibleModels` is set, in every mode
 * including `open`, because the harm (prompts leaving as training data) is not
 * recoverable the way a wrong reachability answer is. Global cross-Region
 * inference (`allowGlobalCrossRegionInference`) is the same kind of opt-in for the
 * same reason: a `global.` profile may process a request outside the deployment's
 * geography.
 */

import { usePermission } from '@/authorization';
import { useMemo, useState } from 'react';
import {
  Badge,
  Button,
  Chip,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
  Spinner,
  Surface,
  Switch,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useModelPolicy, useSaveModelPolicy, useSelectable } from '../api';
import type { ModelPolicy, PolicyMode, SelectableProviderModel, UpdatePolicyInput } from '../types';
import { isValidModelPattern } from '../utils/policyPatterns';

const MODES: PolicyMode[] = ['open', 'allowlist', 'blocklist'];

const MODE_LABEL_KEY: Record<PolicyMode, string> = {
  open: 'AI_MODELS.POLICY.MODE_OPEN',
  allowlist: 'AI_MODELS.POLICY.MODE_ALLOWLIST',
  blocklist: 'AI_MODELS.POLICY.MODE_BLOCKLIST',
};

const MODE_DESCRIPTION_KEY: Record<PolicyMode, string> = {
  open: 'AI_MODELS.POLICY.OPEN_DESCRIPTION',
  allowlist: 'AI_MODELS.POLICY.ALLOWLIST_DESCRIPTION',
  blocklist: 'AI_MODELS.POLICY.BLOCKLIST_DESCRIPTION',
};

const MODE_BADGE_VARIANT: Record<PolicyMode, 'success' | 'primary' | 'warning'> = {
  open: 'success',
  allowlist: 'primary',
  blocklist: 'warning',
};

const pointerKey = (m: { providerId: string; providerModelId: string }) =>
  `${m.providerId}/${m.providerModelId}`;

/** The editable form state; `null` policy ⇒ defaults matching `UpdatePolicySchema`. */
function toDraft(policy: ModelPolicy | null): UpdatePolicyInput {
  return {
    mode: policy?.mode ?? 'open',
    allowedModels: policy?.allowedModels ?? [],
    blockedModels: policy?.blockedModels ?? [],
    allowCustomModels: policy?.allowCustomModels ?? true,
    allowTrainingEligibleModels: policy?.allowTrainingEligibleModels ?? false,
    allowGlobalCrossRegionInference: policy?.allowGlobalCrossRegionInference ?? false,
    requireNamedAlias: policy?.requireNamedAlias ?? false,
    // Not edited here; carried so a save does not clear them (the write is a full replace).
    allowedLocations: policy?.allowedLocations ?? [],
    allowedJurisdictions: policy?.allowedJurisdictions ?? [],
  };
}

export function ModelPolicyEditor() {
  const { t } = useI18n(['workflows', 'common']);
  const { data: policy, isLoading, isError } = useModelPolicy();
  const save = useSaveModelPolicy();
  const { data: selectable } = useSelectable();

  // The form is the server copy plus the user's unsaved edits. `edits` is null
  // until the user touches something, so a fresh server copy (initial load, a
  // save landing) is reflected without an effect; once the user edits, their
  // draft wins until they save or reset. `seenPolicy` detects a server change
  // arriving mid-edit and drops stale edits rather than silently merging.
  const serverDraft = useMemo(() => toDraft(policy ?? null), [policy]);
  const [edits, setEdits] = useState<UpdatePolicyInput | null>(null);
  const [seenPolicy, setSeenPolicy] = useState<ModelPolicy | null | undefined>(policy);
  if (policy !== seenPolicy) {
    setSeenPolicy(policy);
    setEdits(null);
  }
  const draft = edits ?? serverDraft;
  const setDraft = (update: (d: UpdatePolicyInput) => UpdatePolicyInput) =>
    setEdits((e) => update(e ?? serverDraft));
  const resetDraft = () => setEdits(null);

  const [patternText, setPatternText] = useState('');
  const [pickedModel, setPickedModel] = useState('');

  const providerModels = useMemo<SelectableProviderModel[]>(
    () =>
      (selectable ?? []).filter(
        (item): item is SelectableProviderModel => item.kind === 'providerModel'
      ),
    [selectable]
  );

  const listField: 'allowedModels' | 'blockedModels' | null =
    draft.mode === 'allowlist'
      ? 'allowedModels'
      : draft.mode === 'blocklist'
        ? 'blockedModels'
        : null;
  const patterns = listField ? draft[listField] : [];

  const addPattern = (raw: string) => {
    if (!listField) return;
    const value = raw.trim();
    if (!isValidModelPattern(value) || patterns.includes(value)) return;
    setDraft((d) => ({ ...d, [listField]: [...d[listField], value] }));
  };

  const removePattern = (value: string) => {
    if (!listField) return;
    setDraft((d) => ({ ...d, [listField]: d[listField].filter((p) => p !== value) }));
  };

  const handleAddTyped = () => {
    addPattern(patternText);
    setPatternText('');
  };

  const handlePick = (key: string) => {
    setPickedModel(key);
    addPattern(key);
    // Reset so the same model can be re-picked after a removal without the
    // Select believing nothing changed.
    setPickedModel('');
  };

  const isDirty = edits !== null && JSON.stringify(edits) !== JSON.stringify(serverDraft);
  // An allowlist with nothing in it would deny every model; refuse to save that
  // silently rather than let one click lock a tenant out.
  const emptyAllowlist = draft.mode === 'allowlist' && draft.allowedModels.length === 0;
  // Saving the policy needs `models:update`; a reader sees it but cannot change it.
  const { can } = usePermission();
  const mayEdit = can('update', 'Model');
  const canSave = mayEdit && isDirty && !emptyAllowlist && !save.isPending && !isLoading;

  const handleSave = () => {
    save.mutate(
      { input: draft, exists: Boolean(policy) },
      {
        onSuccess: () => toast.success(t('AI_MODELS.POLICY.SAVED')),
        onError: () => toast.error(t('common:ERRORS.GENERIC')),
      }
    );
  };

  if (isLoading) {
    return (
      <div className="flex justify-center py-12" data-testid="policy-loading">
        <Spinner size="lg" />
      </div>
    );
  }

  if (isError) {
    return <p className="text-danger">{t('common:ERRORS.GENERIC')}</p>;
  }

  return (
    <div className="space-y-4">
      <p className="text-text-secondary">{t('AI_MODELS.POLICY.DESCRIPTION')}</p>

      {/* ── Mode ─────────────────────────────────────────────────────── */}
      <Surface variant="card">
        <Surface.Header>
          <div className="flex items-center justify-between">
            <span className="font-medium text-text">{t('AI_MODELS.POLICY.CURRENT_MODE')}</span>
            <Badge variant={MODE_BADGE_VARIANT[draft.mode]}>{t(MODE_LABEL_KEY[draft.mode])}</Badge>
          </div>
        </Surface.Header>
        <Surface.Body>
          <div className="space-y-3">
            <Select
              label={t('AI_MODELS.POLICY.MODE_LABEL')}
              items={MODES.map((id) => ({ id }))}
              selectedKey={draft.mode}
              onSelectionChange={ignoreCleared((key) =>
                setDraft((d) => ({ ...d, mode: key as PolicyMode }))
              )}
            >
              {(item) => (
                <SelectItem id={item.id} textValue={t(MODE_LABEL_KEY[item.id])}>
                  {t(MODE_LABEL_KEY[item.id])}
                </SelectItem>
              )}
            </Select>
            <p className="text-sm text-text-secondary">{t(MODE_DESCRIPTION_KEY[draft.mode])}</p>
          </div>
        </Surface.Body>
      </Surface>

      {/* ── Pattern list (allowlist / blocklist only) ────────────────── */}
      {listField && (
        <Surface variant="card">
          <Surface.Header>
            <span className="font-medium text-text">
              {t(
                listField === 'allowedModels'
                  ? 'AI_MODELS.POLICY.ALLOWED_MODELS'
                  : 'AI_MODELS.POLICY.BLOCKED_MODELS'
              )}
            </span>
          </Surface.Header>
          <Surface.Body>
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2" data-testid="policy-pattern-list">
                {patterns.length === 0 ? (
                  <p className="text-sm text-text-secondary">{t('AI_MODELS.POLICY.NO_PATTERNS')}</p>
                ) : (
                  patterns.map((p) => (
                    <Chip
                      key={p}
                      size="sm"
                      variant={listField === 'allowedModels' ? 'success' : 'danger'}
                      onClose={() => removePattern(p)}
                      closeLabel={t('AI_MODELS.POLICY.REMOVE_PATTERN', { pattern: p })}
                    >
                      {p}
                    </Chip>
                  ))
                )}
              </div>

              {emptyAllowlist && (
                <p className="text-sm text-warning" role="alert">
                  {t('AI_MODELS.POLICY.EMPTY_ALLOWLIST_WARNING')}
                </p>
              )}

              <Select
                label={t('AI_MODELS.POLICY.PICK_MODEL')}
                items={providerModels}
                selectedKey={pickedModel || null}
                onSelectionChange={ignoreCleared(handlePick)}
                placeholder={t('AI_MODELS.POLICY.PICK_MODEL_PLACEHOLDER')}
                disabledKeys={patterns}
              >
                {(m) => (
                  <SelectItem id={pointerKey(m)} textValue={pointerKey(m)}>
                    <span className="font-medium">{m.displayName}</span>
                    <span className="ml-2 text-xs text-text-secondary">{pointerKey(m)}</span>
                  </SelectItem>
                )}
              </Select>

              <div className="flex items-end gap-2">
                <Input
                  label={t('AI_MODELS.POLICY.PATTERN_LABEL')}
                  placeholder="bedrock/anthropic.claude-*"
                  value={patternText}
                  onChange={setPatternText}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleAddTyped();
                    }
                  }}
                  className="flex-1"
                />
                <Button
                  variant="secondary"
                  onPress={handleAddTyped}
                  isDisabled={!isValidModelPattern(patternText)}
                >
                  {t('AI_MODELS.POLICY.ADD_PATTERN')}
                </Button>
              </div>
              <p className="text-xs text-text-secondary">{t('AI_MODELS.POLICY.PATTERN_HELP')}</p>
            </div>
          </Surface.Body>
        </Surface>
      )}

      {/* ── Data handling ────────────────────────────────────────────── */}
      <Surface variant="card">
        <Surface.Header>
          <span className="font-medium text-text">{t('AI_MODELS.POLICY.DATA_HANDLING')}</span>
        </Surface.Header>
        <Surface.Body>
          <div className="space-y-4">
            <Switch
              isSelected={draft.allowTrainingEligibleModels}
              onChange={(isSelected: boolean) =>
                setDraft((d) => ({ ...d, allowTrainingEligibleModels: isSelected }))
              }
            >
              {t('AI_MODELS.POLICY.ALLOW_TRAINING_ELIGIBLE')}
            </Switch>
            <p className="text-sm text-text-secondary">
              {t('AI_MODELS.POLICY.TRAINING_DEFAULT_DENIED')}
            </p>
            <Switch
              isSelected={draft.allowGlobalCrossRegionInference}
              onChange={(isSelected: boolean) =>
                setDraft((d) => ({ ...d, allowGlobalCrossRegionInference: isSelected }))
              }
            >
              {t('AI_MODELS.POLICY.ALLOW_GLOBAL_INFERENCE')}
            </Switch>
            <p className="text-sm text-text-secondary">
              {t('AI_MODELS.POLICY.GLOBAL_INFERENCE_DEFAULT_DENIED')}
            </p>
            <Switch
              isSelected={draft.allowCustomModels}
              onChange={(isSelected: boolean) =>
                setDraft((d) => ({ ...d, allowCustomModels: isSelected }))
              }
            >
              {t('AI_MODELS.POLICY.ALLOW_CUSTOM_MODELS')}
            </Switch>
          </div>
        </Surface.Body>
      </Surface>

      {/* ── Governance ───────────────────────────────────────────────── */}
      <Surface variant="card">
        <Surface.Header>
          <span className="font-medium text-text">{t('AI_MODELS.POLICY.GOVERNANCE')}</span>
        </Surface.Header>
        <Surface.Body>
          <div className="space-y-2">
            <Switch
              isSelected={draft.requireNamedAlias}
              onChange={(isSelected: boolean) =>
                setDraft((d) => ({ ...d, requireNamedAlias: isSelected }))
              }
            >
              {t('AI_MODELS.POLICY.REQUIRE_NAMED_ALIAS')}
            </Switch>
            <p className="text-sm text-text-secondary">
              {t('AI_MODELS.POLICY.REQUIRE_NAMED_ALIAS_HELP')}
            </p>
          </div>
        </Surface.Body>
      </Surface>

      {/* ── Actions ──────────────────────────────────────────────────── */}
      <div className="flex items-center justify-between">
        <span className="text-xs text-text-secondary">
          {policy
            ? t('AI_MODELS.POLICY.LAST_UPDATED', {
                by: policy.updatedBy,
                at: new Date(policy.updatedAt).toLocaleString(),
              })
            : t('AI_MODELS.POLICY.NOT_CONFIGURED')}
        </span>
        <div className="flex gap-2">
          <Button
            variant="ghost"
            onPress={resetDraft}
            isDisabled={!mayEdit || !isDirty || save.isPending}
          >
            {t('common:ACTIONS.RESET')}
          </Button>
          <Button variant="primary" onPress={handleSave} isDisabled={!canSave}>
            {save.isPending ? t('AI_MODELS.POLICY.SAVING') : t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    </div>
  );
}
