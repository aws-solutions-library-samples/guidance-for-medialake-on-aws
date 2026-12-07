/**
 * Pair each managed queue with the dead-letter queue that serves it.
 *
 * A main queue and its redrive DLQ are one unit to an operator ("is anything
 * waiting, and has anything failed out of it?"), but the inventory lists them as
 * two independent rows. On a live deployment that doubled the table: 138 queues,
 * of which 62 DLQs belong to one of the 52 main queues. Pairing by the DLQ's
 * `replayTarget` (the name of the queue a replayed message returns to) turns that
 * into 76 rows. The remaining DLQs are Lambda failure destinations, which have no
 * source queue and stand alone — except a runtime pipeline's step DLQ, which joins
 * its pipeline's row so each pipeline is one row named after the pipeline.
 */

/** The minimum a queue needs to be paired; satisfied by both queue payloads. */
export interface PairableQueue {
  name: string;
  role: string;
  replayTarget?: string;
}

export interface QueuePair<Q extends PairableQueue> {
  /** Stable React key and the full name behind the row's label. */
  name: string;
  /** The queue work arrives on. Absent for a standalone failure destination. */
  main?: Q;
  /** Where failed messages land. Absent when the main queue has no DLQ. */
  dlq?: Q;
  /**
   * On a runtime pipeline's row, the DLQ its state-machine steps fail into. It has
   * no source queue of its own, so without this it would be a second row that
   * looks like a Lambda failure destination.
   */
  stepDlq?: Q;
  /** The pipeline's name, when the row stands for one runtime pipeline. */
  pipeline?: string;
  /**
   * A substring of every DLQ name on the row — what the failed-messages search
   * needs to show this row's failures and nothing else's.
   */
  failureSearch?: string;
}

/**
 * Runtime pipelines provision three queues each, named
 * `{prefix}-{env}-pipe-{Pipeline-Name}-{12 hex}-{trigger|trigger-dlq|step-dlq}`.
 * The hex suffix keeps two pipelines with the same display name apart.
 */
const PIPELINE_QUEUE =
  /^(?<stem>.+-pipe-(?<pipeline>.+)-[0-9a-f]{12})-(?<part>trigger-dlq|step-dlq|trigger)$/;

export interface PipelineQueueName {
  /** Everything before the part suffix; shared by all three of the pipeline's queues. */
  stem: string;
  pipeline: string;
  part: 'trigger' | 'trigger-dlq' | 'step-dlq';
}

export function parsePipelineQueue(name: string): PipelineQueueName | undefined {
  const groups = PIPELINE_QUEUE.exec(name)?.groups;
  if (!groups) return undefined;
  return {
    stem: groups.stem,
    pipeline: groups.pipeline,
    part: groups.part as PipelineQueueName['part'],
  };
}

export function pairQueues<Q extends PairableQueue>(queues: Q[]): QueuePair<Q>[] {
  // A pipeline's step DLQ joins its trigger queue's row. Only when that trigger is
  // present: an orphaned step DLQ (pipeline half torn down) stays visible alone.
  const triggerStems = new Set<string>();
  for (const queue of queues) {
    const parsed = parsePipelineQueue(queue.name);
    if (queue.role !== 'dlq' && parsed?.part === 'trigger') triggerStems.add(parsed.stem);
  }
  const stepDlqFor = new Map<string, Q>();
  const rest = queues.filter((queue) => {
    const parsed = parsePipelineQueue(queue.name);
    if (
      queue.role === 'dlq' &&
      parsed?.part === 'step-dlq' &&
      triggerStems.has(parsed.stem) &&
      !stepDlqFor.has(parsed.stem)
    ) {
      stepDlqFor.set(parsed.stem, queue);
      return false;
    }
    return true;
  });

  const mains = new Map<string, Q>();
  for (const queue of rest) {
    if (queue.role !== 'dlq') mains.set(queue.name, queue);
  }
  const dlqFor = new Map<string, Q>();
  const standalone: Q[] = [];
  for (const queue of rest) {
    if (queue.role !== 'dlq') continue;
    const target = queue.replayTarget ?? '';
    // A second DLQ claiming the same main queue would be a misconfiguration;
    // keep it visible as its own row rather than silently dropping it.
    if (target && mains.has(target) && !dlqFor.has(target)) dlqFor.set(target, queue);
    else standalone.push(queue);
  }
  return [
    ...[...mains.values()].map((main): QueuePair<Q> => {
      const dlq = dlqFor.get(main.name);
      const parsed = parsePipelineQueue(main.name);
      if (parsed?.part === 'trigger') {
        const stepDlq = stepDlqFor.get(parsed.stem);
        return {
          name: main.name,
          main,
          dlq,
          stepDlq,
          pipeline: parsed.pipeline,
          failureSearch: dlq || stepDlq ? parsed.stem : undefined,
        };
      }
      return { name: main.name, main, dlq, failureSearch: dlq?.name };
    }),
    ...standalone.map((dlq) => ({ name: dlq.name, dlq, failureSearch: dlq.name })),
  ];
}

/** Every DLQ on a row, trigger/redrive first. */
export function rowDlqs<Q extends PairableQueue>(pair: QueuePair<Q>): Q[] {
  return [pair.dlq, pair.stepDlq].filter((queue): queue is Q => queue !== undefined);
}

/**
 * The `{prefix}-{env}-` every queue name in the list shares, or `''`.
 *
 * Every managed queue repeats the deployment prefix, so on a narrow table it is
 * the first 7 characters of every row and carries no information. Derived from
 * the names rather than configured: the UI does not know the resource prefix, and
 * a list from two deployments (which a shared account can produce) simply finds no
 * common prefix and shows full names.
 */
export function commonNamePrefix(names: string[]): string {
  if (names.length < 1) return '';
  let prefix = names[0];
  for (const name of names.slice(1)) {
    while (!name.startsWith(prefix)) prefix = prefix.slice(0, -1);
    if (!prefix) return '';
  }
  // Only the deployment prefix — the first two segments, `{prefix}-{env}-` — and
  // only whole segments. Trimming the longest shared prefix eats identity: a page
  // listing one queue and its DLQ shares everything up to `…-trigger`, and would
  // label the pair "trigger" and "trigger-dlq".
  const segments = prefix.split('-');
  if (segments.length < 3) return '';
  return `${segments[0]}-${segments[1]}-`;
}
