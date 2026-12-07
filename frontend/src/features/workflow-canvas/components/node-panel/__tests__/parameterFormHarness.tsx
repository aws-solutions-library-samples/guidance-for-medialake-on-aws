/**
 * A test harness that drives ParameterForm the way the node panel does: state for the
 * values, every group open, and a Submit button that runs the panel's Save validation
 * (`validatePanel`) and passes the values on when there is no problem.
 *
 * The suites that pinned NodeForm's behaviour run against this harness after NodeForm
 * was deleted, so each field type, group, visibility rule and validation they cover is
 * proven on the surface that replaced it.
 */

import { useState } from 'react';
import type { Key } from 'react-aria-components';
import { useI18n } from '@/i18n';
import {
  formParameters,
  parameterDefaults,
  type NodeFieldDescriptor,
} from '../../../api/nodeTypes';
import type { UpstreamNode } from '../../ReferencePicker';
import { ParameterForm } from '../ParameterForm';
import { assignTiers, OTHER_GROUP, REQUIRED_GROUP } from '../parameterTiers';
import { validatePanel } from '../validatePanel';

export interface ParameterFormHarnessProps {
  fields: NodeFieldDescriptor[];
  configSchema?: Record<string, unknown>;
  defaultValues?: Record<string, unknown>;
  onSubmit: (values: Record<string, unknown>) => void;
  upstream?: UpstreamNode[];
  ownInstanceId?: string;
  ownNodeType?: string;
}

export function ParameterFormHarness({
  fields,
  configSchema,
  defaultValues = {},
  onSubmit,
  upstream,
  ownInstanceId,
  ownNodeType,
}: ParameterFormHarnessProps) {
  const { t } = useI18n('workflows');
  const parameters = formParameters(fields);
  const [values, setValues] = useState<Record<string, unknown>>(() => ({
    ...parameterDefaults(parameters),
    ...defaultValues,
  }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const sectionIds = parameters.map((p) => p.section).filter((s): s is string => !!s);
  const [expanded, setExpanded] = useState<Set<Key>>(
    () => new Set<Key>([REQUIRED_GROUP, OTHER_GROUP, ...sectionIds])
  );
  const tiers = assignTiers(parameters, values);

  return (
    <div>
      <ParameterForm
        parameters={parameters}
        values={values}
        onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
        onUseDefault={(name) =>
          setValues((v) => ({ ...v, [name]: parameters.find((p) => p.name === name)?.default }))
        }
        errors={errors}
        context={{ ownInstanceId, ownNodeType, upstream, stepLabel: () => undefined }}
        expanded={expanded}
        onExpandedChange={setExpanded}
        focusParameter={() => {}}
        tiers={tiers}
      />
      <button
        type="button"
        onClick={() => {
          const problems = validatePanel({
            parameters,
            values,
            configSchema,
            tiers,
            findingsFor: () => [],
            t,
          });
          setErrors(Object.fromEntries(problems.map((p) => [p.name, p.message])));
          if (problems.length === 0) onSubmit(values);
        }}
      >
        Submit
      </button>
    </div>
  );
}
