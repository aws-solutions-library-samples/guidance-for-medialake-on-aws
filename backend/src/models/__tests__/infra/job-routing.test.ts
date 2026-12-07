/**
 * The job item's routing writes.
 *
 * `pinJobRoute` is the conditional write the async-job worker makes BEFORE the provider
 * call; `recordRouteAcceptance` records the outcome once. The conditions are the rule:
 * a first pin only on a job with no routing (or the same decision, a redelivery); a
 * reroute only over a `not_accepted` decision; never on a finished job.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { DynamoDBDocumentClient, GetCommand, UpdateCommand } from '@aws-sdk/lib-dynamodb';
import type { JobRouting } from '../../domain/job-routing.js';

const ddbMock = mockClient(DynamoDBDocumentClient);
process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';

const { getJobRouting, pinJobRoute, recordRouteAcceptance, JobTransitionError } = await import(
    '../../infra/invocation-repository.js'
);

const ROUTING: JobRouting = {
    deploymentId: '01JC8ZK0000000000000000002',
    locationId: 'home',
    driverId: 'sagemaker-async',
    driverVersion: '1.0.0',
    routingDecisionId: 'rd_1',
    installationId: '01JC8ZK0000000000000000001',
    attempt: 0,
    acceptance: 'pending',
    decidedAt: '2026-11-09T00:00:00.000Z',
};

const conditionFailed = () =>
    Object.assign(new Error('The conditional request failed'), { name: 'ConditionalCheckFailedException' });

beforeEach(() => ddbMock.reset());

describe('pinJobRoute', () => {
    it('first pin: only on a live job with no routing, or the same decision (redelivery)', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: { routing: ROUTING } });
        await expect(pinJobRoute('t-1', 'job-1', ROUTING, null)).resolves.toEqual(ROUTING);
        const input = ddbMock.commandCalls(UpdateCommand)[0]!.args[0].input;
        expect(input.Key).toEqual({ PK: 'TENANT#t-1', SK: 'JOB#job-1' });
        expect(input.UpdateExpression).toBe('SET #routing = :routing');
        expect(input.ConditionExpression).toBe(
            'attribute_exists(PK) AND NOT #status IN (:term0, :term1) AND ' +
                '(attribute_not_exists(#routing) OR #routing = :null OR #routing.#rid = :rid)',
        );
        expect(input.ExpressionAttributeValues).toMatchObject({
            ':routing': ROUTING,
            ':rid': 'rd_1',
            ':term0': 'succeeded',
            ':term1': 'failed',
        });
    });

    it('reroute: only while the stored decision is the expected one AND not_accepted', async () => {
        const next = { ...ROUTING, routingDecisionId: 'rd_2', attempt: 1 };
        ddbMock.on(UpdateCommand).resolves({ Attributes: { routing: next } });
        await pinJobRoute('t-1', 'job-1', next, 'rd_1');
        const input = ddbMock.commandCalls(UpdateCommand)[0]!.args[0].input;
        expect(input.ConditionExpression).toContain('(#routing.#rid = :prev AND #routing.#acc = :na)');
        expect(input.ExpressionAttributeValues).toMatchObject({ ':prev': 'rd_1', ':na': 'not_accepted' });
    });

    it("returns the other worker's routing when it pinned first", async () => {
        const theirs = { ...ROUTING, routingDecisionId: 'rd_theirs' };
        ddbMock.on(UpdateCommand).rejects(conditionFailed());
        ddbMock.on(GetCommand).resolves({ Item: { status: 'processing', routing: theirs } });
        await expect(pinJobRoute('t-1', 'job-1', ROUTING, null)).resolves.toEqual(theirs);
    });

    it('refuses a finished job, and a missing one', async () => {
        ddbMock.on(UpdateCommand).rejects(conditionFailed());
        ddbMock.on(GetCommand).resolves({ Item: { status: 'succeeded' } });
        await expect(pinJobRoute('t-1', 'job-1', ROUTING, null)).rejects.toMatchObject({
            reason: 'already_terminal',
        });
        ddbMock.on(GetCommand).resolves({});
        await expect(pinJobRoute('t-1', 'job-1', ROUTING, null)).rejects.toBeInstanceOf(JobTransitionError);
    });
});

describe('recordRouteAcceptance', () => {
    it('records the outcome only for the pending decision it names', async () => {
        ddbMock.on(UpdateCommand).resolves({});
        await expect(recordRouteAcceptance('t-1', 'job-1', 'rd_1', 'accepted')).resolves.toBe(true);
        const input = ddbMock.commandCalls(UpdateCommand)[0]!.args[0].input;
        expect(input.UpdateExpression).toBe('SET #routing.#acc = :acc');
        expect(input.ConditionExpression).toBe('#routing.#rid = :rid AND #routing.#acc = :pending');
        expect(input.ExpressionAttributeValues).toEqual({ ':acc': 'accepted', ':rid': 'rd_1', ':pending': 'pending' });
    });

    it('is false, not an error, when the decision is not pending any more', async () => {
        ddbMock.on(UpdateCommand).rejects(conditionFailed());
        await expect(recordRouteAcceptance('t-1', 'job-1', 'rd_1', 'not_accepted')).resolves.toBe(false);
    });
});

describe('getJobRouting', () => {
    it('reads only the routing, strongly consistent', async () => {
        ddbMock.on(GetCommand).resolves({ Item: { routing: ROUTING } });
        await expect(getJobRouting('t-1', 'job-1')).resolves.toEqual(ROUTING);
        expect(ddbMock.commandCalls(GetCommand)[0]!.args[0].input).toMatchObject({
            ProjectionExpression: '#routing',
            ConsistentRead: true,
        });
        ddbMock.on(GetCommand).resolves({ Item: {} });
        await expect(getJobRouting('t-1', 'job-1')).resolves.toBeNull();
    });
});
