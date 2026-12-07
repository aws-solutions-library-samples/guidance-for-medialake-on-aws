/**
 * PresetConfigEditor — edit a preset's `configuration` against the node's schema,
 * with a raw-JSON escape hatch.
 *
 * Both authoring dialogs share this, because both had the same problem: a preset's
 * configuration was edited as a JSON textarea. That is the node's config schema
 * rendered as free text — every field type, enum, range and cross-field constraint
 * the node declares was invisible, and the only feedback on a mistake was the API's
 * 422 after saving.
 *
 * The schema comes from the node VERSION the preset targets, not the node's latest:
 * a preset pinned to `2.0.0` must be edited against 2.0.0's schema, or the form
 * offers fields the preset's own applicability range excludes.
 *
 * The JSON mode is not a fallback for a broken form — it stays because a preset can
 * legitimately hold keys the current schema does not describe (a partial preset
 * authored against an older node version, or a config the seeder wrote), and a
 * schema-driven form would silently drop them on save. Switching modes carries the
 * values across in both directions, so nothing is lost by looking.
 */

import { useEffect, useRef, useState } from 'react';
import { Button, ControlSizeProvider, Spinner, TextArea } from '@/shared/components/ui/primitives';
import { Braces, ListTree } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useNodeVersion } from '@/features/workflow-canvas/api/nodeHooks';
import { formParameters, nodeVersionParameters } from '@/features/workflow-canvas/api/nodeTypes';
import type { Key } from 'react-aria-components';
import { ParameterForm } from '@/features/workflow-canvas/components/node-panel/ParameterForm';
import type { FieldControlHandle } from '@/features/workflow-canvas/components/FieldControl';
import {
  OTHER_GROUP,
  REQUIRED_GROUP,
  assignTiers,
  groupOf,
} from '@/features/workflow-canvas/components/node-panel/parameterTiers';
import { parameterDefaults } from '@/features/workflow-canvas/api/nodeTypes';

export type PresetConfigMode = 'schema' | 'json';

export interface PresetConfigEditorProps {
  nodeId: string;
  /** The node version whose schema the configuration is edited against. */
  targetNodeVersion: string;
  /** Current configuration. Treated as the initial value only. */
  value: Record<string, unknown>;
  /** Fires on every edit, in either mode. */
  onChange: (configuration: Record<string, unknown>) => void;
  /**
   * Reports whether the current JSON text parses. The host disables its submit on
   * `false` — saving unparseable text would send the LAST valid object, silently
   * discarding what the user typed.
   */
  onValidityChange?: (isValid: boolean) => void;
}

export function PresetConfigEditor({
  nodeId,
  targetNodeVersion,
  value,
  onChange,
  onValidityChange,
}: PresetConfigEditorProps) {
  const { t } = useI18n(['workflows', 'common']);
  const nodeVersion = useNodeVersion(nodeId, targetNodeVersion);

  const [mode, setMode] = useState<PresetConfigMode>('schema');
  const [jsonText, setJsonText] = useState(() => JSON.stringify(value, null, 2));
  const [jsonError, setJsonError] = useState<string | null>(null);

  // The boxes edit a SPARSE object: only the keys this preset sets. A partial preset
  // overlays exactly those keys on a step, so a key is never written just because the
  // form showed its default. Seeded once per mount from the incoming value, and nothing
  // is reported until the person edits (mounting emits no change).
  const [config, setConfig] = useState<Record<string, unknown>>(() => ({ ...value }));
  const controls = useRef(new Map<string, FieldControlHandle>());
  const parameters = formParameters(nodeVersionParameters(nodeVersion.data));
  // Every group starts open: authoring a preset is choosing values, not reviewing a step.
  const [expanded, setExpanded] = useState<Set<Key>>(
    () =>
      new Set<Key>([
        REQUIRED_GROUP,
        OTHER_GROUP,
        ...(nodeVersion.data?.sections ?? []).map((section) => section.id),
      ])
  );

  const commit = (next: Record<string, unknown>) => {
    setConfig(next);
    onChange(next);
  };
  const setKey = (name: string, next: unknown) => {
    const updated: Record<string, unknown> = { ...config, [name]: next };
    // A multiselect that depends on this field no longer matches it, as on the canvas.
    for (const p of parameters) {
      if ((p as { dependsOn?: string }).dependsOn === name && p.name in updated)
        updated[p.name] = [];
    }
    // A derived parameter is the server's to compute; never written into a preset.
    for (const p of parameters) if (p.derived) delete updated[p.name];
    commit(updated);
  };
  const clearKey = (name: string) => {
    const updated = { ...config };
    delete updated[name];
    commit(updated);
  };
  const focusParameter = (name: string) => {
    const tiers = assignTiers(parameters, { ...parameterDefaults(parameters), ...config });
    const group = groupOf(tiers, name) ?? OTHER_GROUP;
    setExpanded((prev) => new Set([...prev, group]));
    requestAnimationFrame(() => controls.current.get(name)?.focus());
  };

  const handleJsonChange = (text: string) => {
    setJsonText(text);
    try {
      const parsed = JSON.parse(text) as unknown;
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        // A bare array or scalar parses fine but is not a configuration; the API
        // would reject it with a less specific message.
        setJsonError(t('PRESETS.MANAGEMENT.CONFIG_NOT_AN_OBJECT'));
        onValidityChange?.(false);
        return;
      }
      setJsonError(null);
      onValidityChange?.(true);
      // The boxes pick up what the JSON says when the person switches back.
      commit(parsed as Record<string, unknown>);
    } catch {
      setJsonError(t('PRESETS.MANAGEMENT.CONFIG_INVALID_JSON'));
      onValidityChange?.(false);
    }
  };

  const switchTo = (next: PresetConfigMode) => {
    if (next === 'json') {
      // Carry the form's current values into the text, so switching to inspect
      // the JSON does not show a stale snapshot.
      setJsonText(JSON.stringify(config, null, 2));
      setJsonError(null);
      onValidityChange?.(true);
    }
    setMode(next);
  };

  // Leaving JSON mode with unparseable text would strand the host's submit
  // disabled with no visible cause.
  useEffect(() => {
    if (mode === 'schema') onValidityChange?.(true);
  }, [mode, onValidityChange]);

  const hasSchema = (nodeVersion.data?.parameters?.length ?? 0) > 0;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-text">
          {t('PRESETS.MANAGEMENT.CONFIG_SECTION')}
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => switchTo(mode === 'schema' ? 'json' : 'schema')}
          isDisabled={mode === 'schema' && !hasSchema}
        >
          {mode === 'schema' ? (
            <>
              <Braces className="h-4 w-4" aria-hidden="true" />
              {t('PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON')}
            </>
          ) : (
            <>
              <ListTree className="h-4 w-4" aria-hidden="true" />
              {t('PRESETS.MANAGEMENT.CONFIG_EDIT_AS_FORM')}
            </>
          )}
        </Button>
      </div>

      {mode === 'json' ? (
        <>
          <TextArea
            label={t('PRESETS.MANAGEMENT.CONFIG_LABEL')}
            value={jsonText}
            onChange={handleJsonChange}
            rows={14}
            className="font-mono text-xs"
          />
          {jsonError && (
            <p className="text-sm text-danger" role="alert">
              {jsonError}
            </p>
          )}
        </>
      ) : nodeVersion.isLoading ? (
        <div className="flex justify-center py-8" data-testid="preset-config-schema-loading">
          <Spinner size="lg" label={t('PRESETS.MANAGEMENT.LOADING_SCHEMA')} />
        </div>
      ) : nodeVersion.isError || !nodeVersion.data ? (
        // The schema is unreachable, so the form cannot be built. Fall back to the
        // raw editor rather than blocking the edit entirely — the configuration is
        // still editable, just without field-level help.
        <>
          <p className="text-sm text-warning" role="status">
            {t('PRESETS.MANAGEMENT.SCHEMA_UNAVAILABLE')}
          </p>
          <TextArea
            label={t('PRESETS.MANAGEMENT.CONFIG_LABEL')}
            value={jsonText}
            onChange={handleJsonChange}
            rows={14}
            className="font-mono text-xs"
          />
          {jsonError && (
            <p className="text-sm text-danger" role="alert">
              {jsonError}
            </p>
          )}
        </>
      ) : (
        // The same parameter boxes as the node panel, at the same dense size.
        <ControlSizeProvider size="sm">
          <ParameterForm
            surface="preset"
            parameters={parameters}
            sections={nodeVersion.data.sections}
            values={config}
            onChange={setKey}
            onUseDefault={clearKey}
            context={{ stepLabel: () => undefined }}
            expanded={expanded}
            onExpandedChange={setExpanded}
            registerControl={(name, handle) => {
              if (handle) controls.current.set(name, handle);
              else controls.current.delete(name);
            }}
            focusParameter={focusParameter}
          />
        </ControlSizeProvider>
      )}
    </div>
  );
}

export default PresetConfigEditor;
