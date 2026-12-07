/**
 * Self-hosted model pricing (decision 2026-11-18): compute seconds x the instance's hourly
 * rate. Catalog sync gives each self-hosted row `perComputeSecond` = hourly / 3600 from the
 * Price List; the image job declares `computeSeconds` among its units, so a FLUX run on
 * ml.g5.8xlarge ($3.42/h) is priced on the seconds the container reports.
 */

import { describe, expect, it } from "vitest";

import { pricedAmong } from "../../domain/cost-units.js";
import { calculateCost } from "../../domain/cost-calculator.js";

const IMAGE_UNITS = [
  "images",
  "megapixels",
  "inferenceSteps",
  "outputs",
  "computeSeconds",
] as const;
const pricing = { perComputeSecond: 3.42 / 3600 } as never;

describe("a self-hosted image job", () => {
  it("is priced on compute seconds at the hourly rate", () => {
    const expected = pricedAmong(pricing, [...IMAGE_UNITS]);
    expect(expected).toEqual(["computeSeconds"]);
    const usage = {
      computeSeconds: 12.813,
      images: 1,
      inferenceSteps: 4,
      megapixels: 1.048576,
    };
    const cost = calculateCost({ metadata: { pricing } }, usage, { expected });
    expect(cost.totalCost).toBeCloseTo((12.813 * 3.42) / 3600, 10);
  });

  it("is unknown, not free, when the container reported no compute seconds", () => {
    const expected = pricedAmong(pricing, [...IMAGE_UNITS]);
    const cost = calculateCost(
      { metadata: { pricing } },
      { images: 1 },
      { expected },
    );
    expect(cost.totalCost).toBeNull();
  });
});
