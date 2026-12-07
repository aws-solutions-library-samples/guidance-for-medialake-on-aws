/**
 * Self-hosted text-generation models in the catalog (vllm-async): a row per
 * installed model, text in and text out, declared async, with the package's token bounds.
 */

import { describe, expect, it } from "vitest";

import { deriveCapabilities } from "../../domain/catalog-resolver.js";
import { catalogRow } from "../../infra/runtime-descriptors.js";
import {
  syncInternalTextGenerateModels,
  textGenerateEntryFromRuntime,
} from "../../workers/catalog-sync/sync-internal-text-generate.js";
import { fixtureView, modelItem } from "../infra/runtime-fixture.js";

const REPO = "Qwen/Qwen2.5-7B-Instruct";
const PMID = `huggingface/${REPO}#default`;
const REV = "a09a35458c702b33eeacc393d103063234e8bc28";

function qwenRow(edit: (catalog: Record<string, unknown>) => void = () => {}) {
  const view = fixtureView((fx) => {
    const model = modelItem(fx);
    model.provider_model_id = PMID;
    model.source_key = `hf:${REPO}#default`;
    model.desired_version = REV;
    const descriptor = model.descriptor as Record<string, unknown>;
    descriptor.provider_model_id = PMID;
    descriptor.source_key = `hf:${REPO}#default`;
    descriptor.desired_version = REV;
    descriptor.capability = "text";
    const catalog = descriptor.catalog as Record<string, unknown>;
    catalog.display_name = "Qwen2.5-7B-Instruct";
    catalog.speech = null;
    catalog.trust = "reviewed";
    catalog.trust_evidence = null;
    catalog.text = {
      context_length: 32768,
      max_model_len: 16384,
      max_output_tokens: 4096,
    };
    catalog.source = {
      type: "huggingface",
      repo: REPO,
      revision: REV,
      variant: "default",
      profile: "vllm-async",
      admin_import: false,
      gated: false,
    };
    edit(catalog);
  });
  return catalogRow(view, "home");
}

describe("textGenerateEntryFromRuntime", () => {
  it("publishes a vllm-async model as an async chat model with its token bounds", () => {
    const entry = textGenerateEntryFromRuntime(qwenRow());
    expect(entry?.modelId).toBe(PMID);
    const [row] = syncInternalTextGenerateModels("t-1", [entry!]);
    expect(row).toMatchObject({
      providerId: "internal",
      providerModelId: PMID,
      modelName: "Qwen2.5-7B-Instruct",
      providerName: "Hugging Face (self-hosted)",
      inputModalities: ["text"],
      outputModalities: ["text"],
      transport: "internal-sagemaker",
      metadata: {
        invocationMode: "async",
        maxInputTokens: 12288,
        maxOutputTokens: 4096,
      },
    });
    expect(deriveCapabilities(row!)).toContain("chat");
  });

  it("publishes nothing without a usable chat contract, or for another profile", () => {
    expect(
      textGenerateEntryFromRuntime(qwenRow((c) => (c.text = null))),
    ).toBeNull();
    expect(
      textGenerateEntryFromRuntime(
        qwenRow(
          (c) => (c.text = { max_model_len: 4096, max_output_tokens: 4096 }),
        ),
      ),
    ).toBeNull();
    expect(
      textGenerateEntryFromRuntime(
        qwenRow(
          (c) => ((c.source as Record<string, unknown>).profile = "tei-async"),
        ),
      ),
    ).toBeNull();
  });
});
