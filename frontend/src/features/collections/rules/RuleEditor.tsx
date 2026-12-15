/**
 * RuleEditor: create or edit one rule.
 *
 * The rule is a document over the catalog Search returns for its target
 * (`GET /search/rule-fields`), edited with the controlled `RuleFilterBar`. A live count comes
 * from `POST /collections/{id}/rules/preview` while the document is complete, and Search's
 * validation messages come back per path and are shown on the condition they name. "Start from
 * current search" converts the filters of the search the user has open and lists what a rule
 * cannot hold, so the saved rule is never silently wider than the search it came from.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useSearchFilters } from '@/features/search';
import { Button, Input, Select, SelectItem, toast } from '@/shared/components/ui/primitives';
import { useCreateRule, usePreviewRule, useRuleFields, useUpdateRule } from '../api';
import type { CollectionRule, RuleDocument, RulePreviewResult, RuleTarget } from '../types';
import {
  DEFAULT_LIMITS,
  documentProblem,
  emptyDocument,
  groupViolations,
  pruneEmptyGroups,
  violationsFromError,
  type PathMessage,
} from './document';
import { convertSearchToRule, type UnconvertedPart } from './fromSearch';
import { RuleFacetPicker } from './RuleFacetPicker';
import { RuleFilterBar } from './RuleFilterBar';

export interface RuleEditorProps {
  collectionId: string;
  /** The rule being edited; omit to create one. */
  rule?: CollectionRule;
  /** On a new rule, fill the document from the open search's filters once the catalog loads. */
  startFromCurrentSearch?: boolean;
  onDone: () => void;
  onCancel: () => void;
}

export const PREVIEW_DEBOUNCE_MS = 500;

const TARGETS: RuleTarget[] = ['asset', 'entity'];

/** What the editor can say about a failed save beyond Search's own per-path messages. */
function saveErrorKey(error: unknown): string {
  const code = (error as { code?: string } | null)?.code;
  switch (code) {
    case 'RULE_LIMIT_EXCEEDED':
      return 'RULES.ERROR.LIMIT';
    case 'SAVED_MATCH_LIMIT_EXCEEDED':
      return 'RULES.ERROR.SAVED_MATCH_LIMIT';
    case 'VERSION_CONFLICT':
    case 'RULE_CONFLICT':
      return 'RULES.ERROR.CONFLICT';
    case 'RULE_DELETING':
      return 'RULES.ERROR.DELETING';
    default:
      return 'RULES.ERROR.SAVE';
  }
}

export function RuleEditor({
  collectionId,
  rule,
  startFromCurrentSearch = false,
  onDone,
  onCancel,
}: RuleEditorProps) {
  const { t } = useI18n(['collections', 'common']);
  const isEdit = Boolean(rule);

  const [name, setName] = useState(rule?.name ?? '');
  const [document, setDocument] = useState<RuleDocument>(rule?.document ?? emptyDocument('asset'));
  const [violations, setViolations] = useState<PathMessage[]>([]);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [unconverted, setUnconverted] = useState<UnconvertedPart[] | null>(null);
  const [previewed, setPreviewed] = useState<{ key: string; result: RulePreviewResult } | null>(
    null
  );

  const { data: catalog, isError: catalogFailed } = useRuleFields(document.target);
  const limits = catalog?.limits ?? DEFAULT_LIMITS;
  const searchFilters = useSearchFilters();

  const createRule = useCreateRule();
  const updateRule = useUpdateRule();
  const previewRule = usePreviewRule();

  const edit = (next: RuleDocument) => {
    setDocument(next);
    setViolations([]);
    setSaveError(null);
  };

  // What Search is sent: the document without the empty groups the user has not filled yet.
  const sendable = useMemo<RuleDocument>(
    () => ({ ...document, match: pruneEmptyGroups(document.match) ?? document.match }),
    [document]
  );
  const problem = documentProblem(sendable, limits);
  const sendableKey = JSON.stringify(sendable);

  // Live count. Debounced, and an answer for a document the user has since changed is dropped.
  const latest = useRef(0);
  const { mutate: runPreview } = previewRule;
  useEffect(() => {
    if (problem) return;
    const ticket = ++latest.current;
    const timer = setTimeout(() => {
      runPreview(
        { collectionId, data: { document: JSON.parse(sendableKey) as RuleDocument } },
        {
          onSuccess: (result) => {
            if (ticket === latest.current) setPreviewed({ key: sendableKey, result });
          },
          onError: (error) => {
            if (ticket === latest.current) setViolations(violationsFromError(error));
          },
        }
      );
    }, PREVIEW_DEBOUNCE_MS);
    return () => clearTimeout(timer);
    // `problem` is derived from `sendableKey`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sendableKey, collectionId, runPreview]);

  // An answer counts only for the document it was asked about.
  const preview = previewed?.key === sendableKey ? previewed.result : null;
  const grouped = useMemo(() => groupViolations(violations), [violations]);

  const startFromSearch = () => {
    if (!catalog) return;
    const result = convertSearchToRule(searchFilters, catalog);
    edit(result.document);
    setUnconverted(result.unconverted);
  };

  const autoStarted = useRef(false);
  useEffect(() => {
    if (!startFromCurrentSearch || rule || !catalog || autoStarted.current) return;
    autoStarted.current = true;
    startFromSearch();
    // Runs once, when the catalog first arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [startFromCurrentSearch, rule, catalog]);

  const changeTarget = (next: RuleTarget) => {
    if (next === document.target) return;
    edit(emptyDocument(next));
    setUnconverted(null);
  };

  const canSave =
    name.trim().length > 0 && !problem && !createRule.isPending && !updateRule.isPending;

  const handleSave = () => {
    if (!canSave) return;
    const callbacks = {
      onSuccess: () => {
        toast.success(t(isEdit ? 'RULES.SAVED_EDIT' : 'RULES.SAVED_CREATE'));
        onDone();
      },
      onError: (error: unknown) => {
        const found = violationsFromError(error);
        setViolations(found);
        setSaveError(found.length > 0 ? 'RULES.ERROR.INVALID' : saveErrorKey(error));
      },
    };
    if (rule) {
      updateRule.mutate(
        {
          collectionId,
          ruleId: rule.ruleId,
          data: { name: name.trim(), document: sendable, expectedRuleVersion: rule.ruleVersion },
        },
        callbacks
      );
    } else {
      createRule.mutate(
        { collectionId, data: { name: name.trim(), document: sendable } },
        callbacks
      );
    }
  };

  const targetItems = TARGETS.map((id) => ({ id, label: t(`RULES.TARGET.${id.toUpperCase()}`) }));
  const problemKey = problem ? `RULES.PROBLEM.${problem}` : null;

  return (
    <div className="space-y-4" data-testid="rule-editor">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_12rem]">
        <Input
          label={t('RULES.NAME')}
          value={name}
          onChange={setName}
          placeholder={t('RULES.NAME_PLACEHOLDER')}
          maxLength={255}
          data-testid="rule-name"
        />
        {isEdit ? (
          <div>
            <span className="mb-1 block text-sm font-medium text-[var(--color-text)]">
              {t('RULES.TARGET_LABEL')}
            </span>
            <p className="py-2 text-sm text-[var(--color-text)]" data-testid="rule-target-fixed">
              {t(`RULES.TARGET.${document.target.toUpperCase()}`)}
            </p>
          </div>
        ) : (
          <Select
            label={t('RULES.TARGET_LABEL')}
            selectedKey={document.target}
            onSelectionChange={(key) => key && changeTarget(key as RuleTarget)}
            items={targetItems}
            data-testid="rule-target"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          onPress={startFromSearch}
          isDisabled={!catalog}
          data-testid="rule-from-search"
        >
          <Search className="mr-1 h-4 w-4" />
          {t('RULES.FROM_SEARCH.USE_FILTERS')}
        </Button>
        <span className="text-xs text-[var(--color-text-secondary)]">
          {t('RULES.FROM_SEARCH_HINT')}
        </span>
      </div>

      {unconverted && (
        <div
          role="status"
          className="rounded-md border border-[var(--color-border)] bg-[var(--color-surface-secondary)] p-3 text-sm"
          data-testid="rule-unconverted"
        >
          {unconverted.length === 0 ? (
            <p>{t('RULES.CONVERTED_ALL')}</p>
          ) : (
            <>
              <p className="font-medium text-[var(--color-text)]">
                {t('RULES.UNCONVERTED_TITLE', { count: unconverted.length })}
              </p>
              <ul className="mt-1 list-disc pl-5 text-[var(--color-text-secondary)]">
                {unconverted.map((part, i) => (
                  <li key={`${part.kind}:${part.detail}:${i}`}>
                    {t(`RULES.UNCONVERTED.${part.kind}`, { detail: part.detail })}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}

      {catalogFailed ? (
        <p
          role="alert"
          className="text-sm text-[var(--color-danger)]"
          data-testid="rule-fields-error"
        >
          {t('RULES.FIELDS_ERROR')}
        </p>
      ) : (
        <>
          <RuleFilterBar
            value={document}
            onChange={edit}
            catalog={catalog}
            errors={grouped}
            isDisabled={createRule.isPending || updateRule.isPending}
          />
          <RuleFacetPicker value={document} onChange={edit} catalog={catalog} />
        </>
      )}

      <div
        className="rounded-md bg-[var(--color-surface-secondary)] p-3 text-sm"
        aria-live="polite"
        data-testid="rule-preview"
      >
        {problemKey ? (
          <span className="text-[var(--color-text-secondary)]">{t(problemKey, { ...limits })}</span>
        ) : previewRule.isPending || !preview ? (
          <span className="text-[var(--color-text-secondary)]">
            {violations.length > 0 ? t('RULES.PREVIEW_INVALID') : t('RULES.PREVIEW_COUNTING')}
          </span>
        ) : (
          <span className="text-[var(--color-text)]">
            {t('RULES.PREVIEW_COUNT', { count: preview.count })}
          </span>
        )}
        {!problemKey && !previewRule.isPending && preview && preview.count === 0 && (
          <p className="mt-1 text-[var(--color-warning)]" data-testid="rule-preview-zero">
            {t('RULES.PREVIEW_ZERO_WARNING')}
          </p>
        )}
      </div>

      {saveError && (
        <p
          role="alert"
          className="text-sm text-[var(--color-danger)]"
          data-testid="rule-save-error"
        >
          {t(saveError)}
        </p>
      )}

      <div className="flex justify-end gap-2">
        <Button variant="ghost" onPress={onCancel} data-testid="rule-cancel">
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSave}
          isDisabled={!canSave}
          isPending={createRule.isPending || updateRule.isPending}
          data-testid="rule-save"
        >
          {t(isEdit ? 'RULES.SAVE_EDIT' : 'RULES.SAVE_CREATE')}
        </Button>
      </div>
    </div>
  );
}
