/**
 * SourceSettingsForm — one watched source's settings, as the connector type declares them.
 *
 * A connector type's `sourceParameters` say what each of its sources carries (how it is
 * divided into assets, how much new media is announced for analysis at a time); the
 * platform renders them with the same form every connector's own settings use and
 * validates them against the type's `sourceConfigSchema`, so no surface knows a
 * connector type. The host owns the commit (a dialog's Save / Watch), reads the values
 * through `onChange` and gates on `isValid`.
 */

import { useCallback, useMemo, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { NodeForm } from '@/features/workflow-canvas/components/NodeForm';
import {
  jsonSchemaToZod,
  type JSONSchema7,
} from '@/features/workflow-canvas/utils/jsonSchemaToZod';
import { problemsByField, refusalProblems, settingsForRequest } from '../../model/settings';
import type { ConnectorSettings } from '../../types';
import { sourceFormParameters, type SourceDeclaration } from './sourceDeclaration';

/** What the host sends and whether the schema accepts it. */
export interface SourceSettingsState {
  config: ConnectorSettings;
  isValid: boolean;
}

export interface SourceSettingsFormProps {
  declaration: SourceDeclaration;
  /** The stored settings (editing) or the declared defaults (watching). */
  initial: ConnectorSettings | null | undefined;
  onChange: (state: SourceSettingsState) => void;
  /** The service's refusal of the last save, placed beside its fields. */
  refusal?: unknown;
}

const noop = () => undefined;

export function SourceSettingsForm({
  declaration,
  initial,
  onChange,
  refusal,
}: SourceSettingsFormProps) {
  const parameters = useMemo(() => sourceFormParameters(declaration), [declaration]);
  const zodSchema = useMemo(
    () => jsonSchemaToZod((declaration.sourceConfigSchema ?? {}) as JSONSchema7),
    [declaration]
  );
  // Seeded once; the form owns its state from there.
  const [initialValues] = useState<ConnectorSettings>(() => ({
    ...(declaration.sourceDefaults ?? {}),
    ...(initial ?? {}),
  }));
  const problems = useMemo(
    () => (refusal ? problemsByField(parameters, refusalProblems(refusal)) : null),
    [parameters, refusal]
  );

  // Stable: NodeForm re-emits its values whenever this callback changes identity, and a
  // host that stores the emitted state would otherwise re-render into a loop.
  const handleValuesChange = useCallback(
    (values: Record<string, unknown>) => {
      const config = settingsForRequest(parameters, values);
      onChange({ config, isValid: zodSchema.safeParse(config).success });
    },
    [parameters, zodSchema, onChange]
  );

  return (
    <div className="space-y-3" data-testid="source-settings-form">
      {problems && problems.unplaced.length > 0 && (
        <div
          className="flex items-start gap-2 rounded-md border border-danger/40 bg-danger/5 p-3"
          role="alert"
          data-testid="source-settings-refusal"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
          <ul className="min-w-0 space-y-0.5 text-xs text-text-secondary">
            {problems.unplaced.map((problem, index) => (
              <li key={`${problem.field}-${index}`}>
                {problem.field ? `${problem.field}: ${problem.message}` : problem.message}
              </li>
            ))}
          </ul>
        </div>
      )}
      <NodeForm
        fields={parameters}
        configSchema={declaration.sourceConfigSchema ?? undefined}
        defaultValues={initialValues}
        hideActions
        validateOnChange
        onSubmit={noop}
        onValuesChange={handleValuesChange}
        errors={problems?.byField}
      />
    </div>
  );
}
