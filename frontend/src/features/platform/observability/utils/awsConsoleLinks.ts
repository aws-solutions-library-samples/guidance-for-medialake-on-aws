/**
 * AWS Management Console deep links, pre-filtered where the console allows it.
 *
 * A link that lands on an unfiltered console page is barely better than a bookmark —
 * the operator still has to find the domain and re-enter the time range they were
 * already looking at. So each of these carries as much of the current context as the
 * target console supports.
 *
 * Two console quirks are worth knowing, because both look like bugs otherwise:
 * CloudWatch encodes its deep-link state in the URL *fragment* using a bespoke
 * scheme in which `/` `?` `&` `=` must be percent-escaped a second time, and the
 * region appears both in the host and in the fragment.
 */

export interface ConsoleLinkContext {
  region: string;
  /** Deployment prefix and environment, e.g. `ex2-dev`, for log-group filtering. */
  namePrefix: string;
  /** Window bounds as ISO-8601, so the console opens on the range being viewed. */
  start?: string;
  end?: string;
}

/**
 * Double-encode a value for CloudWatch's fragment-based deep-link scheme.
 *
 * The console parses its own mini-format out of the fragment, so a raw `/` inside a
 * log-group name terminates the value early and the link silently opens an empty
 * query instead of failing visibly.
 */
function cwEscape(value: string): string {
  return encodeURIComponent(value).replace(
    /[!'()*]/g,
    (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`
  );
}

function consoleHost(region: string): string {
  return `https://${region}.console.aws.amazon.com`;
}

/**
 * CloudWatch Logs Insights, pre-filtered to a domain's log groups and time range.
 *
 * The log-group *prefix* rather than an enumerated list: the set of functions in a
 * domain changes with every deploy, and a hardcoded list would quietly stop covering
 * the newest one.
 */
export function logsInsightsUrl(domain: string, context: ConsoleLinkContext): string {
  const prefix = `/aws/lambda/${context.namePrefix}-lambda-${domain}`;
  const query = ['fields @timestamp, @message', '| sort @timestamp desc', '| limit 200'].join('\n');

  const parts = [
    `~(end~'${context.end ?? ''}`,
    `~start~'${context.start ?? ''}`,
    `~timeType~'ABSOLUTE~tz~'UTC`,
    `~editorString~'${cwEscape(query)}`,
    `~source~(~'${cwEscape(prefix)})`,
  ].join('');

  return `${consoleHost(context.region)}/cloudwatch/home?region=${context.region}#logsV2:logs-insights$3FqueryDetail$3D${parts})`;
}

/** The CloudWatch alarms list, filtered to this deployment's alarms. */
export function alarmsUrl(context: ConsoleLinkContext): string {
  return `${consoleHost(context.region)}/cloudwatch/home?region=${context.region}#alarmsV2:?search=${encodeURIComponent(context.namePrefix)}`;
}

/** One alarm's detail page. */
export function alarmDetailUrl(alarmName: string, context: ConsoleLinkContext): string {
  return `${consoleHost(context.region)}/cloudwatch/home?region=${context.region}#alarmsV2:alarm/${encodeURIComponent(alarmName)}`;
}

/** The SQS console for a single queue, by ARN. */
export function queueUrl(arn: string, context: ConsoleLinkContext): string {
  return `${consoleHost(context.region)}/sqs/v3/home?region=${context.region}#/queues/${encodeURIComponent(arn)}`;
}

/** CloudFormation stacks for this deployment, so a deploy marker can be opened. */
export function stacksUrl(context: ConsoleLinkContext): string {
  return `${consoleHost(context.region)}/cloudformation/home?region=${context.region}#/stacks?filteringText=${encodeURIComponent(context.namePrefix)}`;
}

/** The X-Ray trace map, scoped to the window being viewed. */
export function traceMapUrl(context: ConsoleLinkContext): string {
  const range =
    context.start && context.end
      ? `?timeRange=${encodeURIComponent(`${context.start}~${context.end}`)}`
      : '';
  return `${consoleHost(context.region)}/xray/home?region=${context.region}#/service-map${range}`;
}
