/** The chip's label order, as run start resolves it. */
import { describe, it, expect } from 'vitest';
import fc from 'fast-check';
import { chipModelId } from '../modelLabel';

const id = fc.stringMatching(/^[a-z][a-z0-9-]{0,8}$/);
const options = fc.record({
  defaultModelProfileId: id,
  userDefaultModelProfileId: fc.option(id, { nil: null }),
  models: fc.array(fc.record({ modelProfileId: id, displayName: fc.string() }), { maxLength: 5 }),
});

describe('chipModelId', () => {
  it('prefers the last resolved model, then the session choice', () => {
    fc.assert(
      fc.property(options, id, fc.option(id, { nil: null }), (o, resolved, selected) => {
        expect(chipModelId(o, resolved, selected)).toBe(resolved);
      })
    );
    fc.assert(
      fc.property(options, id, (o, selected) => {
        expect(chipModelId(o, null, selected)).toBe(selected);
      })
    );
  });

  it('then the saved default only while it is offered, else the agent default', () => {
    fc.assert(
      fc.property(options, (o) => {
        const offered = o.models.some((m) => m.modelProfileId === o.userDefaultModelProfileId);
        const expected =
          o.userDefaultModelProfileId && offered
            ? o.userDefaultModelProfileId
            : o.defaultModelProfileId;
        expect(chipModelId(o, null, null)).toBe(expected);
      })
    );
  });

  it('names nothing before the options load', () => {
    expect(chipModelId(undefined, null, null)).toBeUndefined();
  });
});
