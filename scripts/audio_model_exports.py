#!/usr/bin/env python3
"""Export recipes for audio model artifacts that have no published ONNX.

Some weights publish PyTorch only. The forced aligner is the case this exists for:
``jonatasgrosman/wav2vec2-large-xlsr-53-english`` ships ``model.safetensors`` and no graph,
and the only ONNX of those exact weights used to be one exported by hand for another
deployment and read cross-account — which failed ``HeadObject`` with 403 in every account
but that one.

So each deployment BUILDS the graph itself, in the install-time staging job
(``scripts/model_runtime/stage_bundle.py``), from pinned public inputs:

* the inputs are the package manifest's ``export`` sources — an ``https://`` URL at a
  fixed revision plus a SHA-256 each, verified before the recipe reads a byte;
* the recipe is a function here, keyed by the manifest's ``recipe`` id;
* the tool versions are pinned in ``scripts/requirements-audio-export.txt``;
* the OUTPUT is still pinned by SHA-256 like every other artifact. That holds because the
  export is byte-deterministic for fixed inputs and fixed tool versions — verified on
  macOS arm64 and on Linux aarch64 — so a digest mismatch means an input or a tool
  changed, and the build fails before anything is uploaded.

Heavy imports (torch, transformers, onnxruntime) happen inside the recipe, so importing
this module — which the staging script does unconditionally — needs none of them.

Local use, against already-downloaded sources::

    python scripts/audio_model_exports.py wav2vec2-ctc-onnx-int8 --src DIR --out OUTDIR

"""

from __future__ import annotations

import argparse
import pathlib
import sys
import tempfile
from collections.abc import Callable

#: One second of silence at 16 kHz: the trace input. Its VALUES never reach the graph
#: (every axis that depends on length is declared dynamic), but its SHAPE fixes nothing
#: either, so any length above the conv stack's receptive field works.
_TRACE_SAMPLES = 16000

#: Opset of the published graph the aligner was validated against (opset 18, which also
#: gives LayerNormalization as one fused op). Changing it changes the graph bytes.
_OPSET = 18


def export_wav2vec2_ctc_int8(src: pathlib.Path, out: pathlib.Path) -> None:
    """``Wav2Vec2ForCTC`` → ONNX (opset 18) → dynamic int8 quantisation of every MatMul.

    Mirrors the graph the aligner was proven against, op for op: TorchScript export with
    ``input_values [batch_size, sequence_length] → logits``, then onnxruntime's
    ``quantize_dynamic`` with QInt8 weights, per-tensor, MatMul only — the feature
    encoder's convolutions and the attention score products stay float, as they do in
    that graph (146 MatMulInteger, 48 MatMul, 8 Conv).

    Args:
        src: Directory holding the pinned ``config.json`` and ``model.safetensors``.
        out: Output DIRECTORY; the graph is written as ``model_quantized.onnx``.
    """
    import torch  # noqa: PLC0415
    from onnxruntime.quantization import QuantType, quantize_dynamic  # noqa: PLC0415
    from transformers import Wav2Vec2ForCTC  # noqa: PLC0415

    torch.manual_seed(0)
    model = Wav2Vec2ForCTC.from_pretrained(str(src), use_safetensors=True)
    model.eval()
    with tempfile.TemporaryDirectory() as tmp:
        fp32 = pathlib.Path(tmp) / "model.onnx"
        with torch.no_grad():
            torch.onnx.export(
                model,
                (torch.zeros(1, _TRACE_SAMPLES, dtype=torch.float32),),
                str(fp32),
                input_names=["input_values"],
                output_names=["logits"],
                dynamic_axes={
                    "input_values": {0: "batch_size", 1: "sequence_length"},
                    # Only the batch axis is NAMED. The frame axis is left for the
                    # exporter's shape inference to derive from sequence_length through
                    # the conv stack, which is what the graph the aligner was validated
                    # against carries — and naming it here changes the graph bytes.
                    "logits": {0: "batch_size"},
                },
                opset_version=_OPSET,
                do_constant_folding=True,
                dynamo=False,
            )
        # The fp32 graph (1.26 GB of weights) is freed before quantising so peak memory is
        # one model's worth plus the quantiser's working set, not two models.
        del model
        out.mkdir(parents=True, exist_ok=True)
        quantize_dynamic(
            str(fp32),
            str(out / "model_quantized.onnx"),
            weight_type=QuantType.QInt8,
            op_types_to_quantize=["MatMul"],
            per_channel=False,
        )


def export_whisper_ct2_int8(src: pathlib.Path, out: pathlib.Path) -> None:
    """A Hugging Face Whisper checkpoint → CTranslate2, weights quantised to int8.

    What ``ct2-transformers-converter --quantization int8`` does, called in-process. From
    ``openai/whisper-large-v3-turbo`` at its pinned revision this reproduces m2cv6's own
    ``model.bin``, ``config.json`` and ``vocabulary.json`` BYTE FOR BYTE — the conversion
    m2cv6 ships was made exactly this way, and this is how every deployment now makes it
    from the public checkpoint instead of copying it.

    The tokenizer and the feature-extractor config are NOT outputs here: they are the
    checkpoint's own files, pinned and fetched directly, because the converter only
    copies them.

    Args:
        src: Directory holding the checkpoint (``config.json``, ``model.safetensors``,
            ``generation_config.json`` and the tokenizer files the converter reads to
            build ``vocabulary.json``).
        out: Output DIRECTORY; receives ``model.bin``, ``config.json``, ``vocabulary.json``.
    """
    from ctranslate2.converters import TransformersConverter  # noqa: PLC0415

    TransformersConverter(str(src)).convert(str(out), quantization="int8", force=True)


#: Recipe id → function ``(src_dir, out_dir)``. The id is what ``ArtifactPin.upstream``
#: names after ``export://``; each pin then selects its file out of ``out_dir`` by
#: ``member``. Renaming a recipe is a re-pin, because the registry and this table must agree.
def export_decider_onnx_q8(src: pathlib.Path, out: pathlib.Path) -> None:
    """strands-decider-2B-hobson-v21 -> ONNX 8-bit bundle (decoder, embeddings, vision, head).

    The body lives in ``scripts/decider_export/`` (it carries a 3,000-line weight-name
    mapping). Heavy imports happen inside, so importing this module stays cheap.
    """
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from decider_export import export_decider_onnx_q8 as _run  # noqa: PLC0415

    _run(src, out)


#: Recipe -> requirements file. A recipe absent here uses the shared
#: ``requirements-audio-export.txt``. A recipe that needs different tool versions MUST
#: declare its own file rather than move the shared pins, because those pins are part of
#: every other recipe's output digest.
EXPORT_REQUIREMENTS: dict[str, str] = {
    "decider-onnx-q8": "scripts/requirements-decider-export.txt",
    "qwen-lora-gguf": "scripts/requirements-router-export.txt",
}

#: The adapter tarball's file name among a qwen-lora-gguf recipe's sources.
ROUTER_ADAPTER_SOURCE = "adapter.tar.gz"
#: Environment variable naming the llama.cpp tree (vendored in llama-cpp-python 0.3.35) whose
#: converter runs and whose ``build/bin/llama-quantize`` is built.
LLAMA_CPP_ENV = "LLAMA_CPP_DIR"


def export_qwen_lora_gguf(src: pathlib.Path, out: pathlib.Path) -> None:
    """LoRA adapter merged onto the pinned Qwen base → f16 GGUF → ``Q5_K_M``.

    The Search intent router's recipe. Its sources are the adapter tarball
    (``adapter.tar.gz``) and the base model's files at the pinned revision; nothing is read
    from the Hub at run time. The merge runs in float32 on one thread, so the merged weights
    do not depend on the BLAS blocking order, and are saved as float16. Conversion and
    quantization use the llama.cpp revision vendored in llama-cpp-python 0.3.35, built
    without host-specific instructions, so the GGUF bytes are fixed by the inputs and the
    pinned tools.

    Args:
        src: Directory holding ``adapter.tar.gz`` and the base model files.
        out: Output DIRECTORY; the model is written as ``model.gguf``.
    """
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    import torch  # noqa: PLC0415
    from peft import PeftModel  # noqa: PLC0415
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    llama = pathlib.Path(os.environ.get(LLAMA_CPP_ENV, "/opt/llama.cpp"))
    quantizer = llama / "build" / "bin" / "llama-quantize"
    if not (llama / "convert_hf_to_gguf.py").is_file() or not quantizer.is_file():
        raise SystemExit(
            f"{LLAMA_CPP_ENV}={llama} has no converter or built llama-quantize"
        )
    torch.manual_seed(0)
    torch.set_num_threads(1)
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        adapter = work / "adapter"
        adapter.mkdir()
        root = adapter.resolve()
        with tarfile.open(src / ROUTER_ADAPTER_SOURCE, "r:*") as tar:
            for member in tar.getmembers():
                if not str((adapter / member.name).resolve()).startswith(str(root)):
                    raise SystemExit(f"unsafe path in adapter tarball: {member.name!r}")
            tar.extractall(adapter)  # noqa: S202 - every member validated above
        if not (adapter / "adapter_config.json").is_file():
            raise SystemExit("adapter.tar.gz has no adapter_config.json at its root")
        base = AutoModelForCausalLM.from_pretrained(str(src), dtype=torch.float32)
        merged = PeftModel.from_pretrained(base, str(adapter)).merge_and_unload()
        merged = merged.to(torch.float16)
        hf = work / "merged"
        merged.save_pretrained(str(hf))
        # The adapter's tokenizer carries the added tokens from training.
        has_tokenizer = (adapter / "tokenizer.json").is_file() or (
            adapter / "tokenizer_config.json"
        ).is_file()
        AutoTokenizer.from_pretrained(
            str(adapter if has_tokenizer else src)
        ).save_pretrained(str(hf))
        f16 = work / "model.f16.gguf"
        subprocess.run(  # noqa: S603 - fixed tool and derived paths
            [
                sys.executable,
                str(llama / "convert_hf_to_gguf.py"),
                str(hf),
                "--outfile",
                str(f16),
                "--outtype",
                "f16",
            ],
            check=True,
        )
        subprocess.run(
            [str(quantizer), str(f16), str(out / "model.gguf"), "Q5_K_M", "1"],
            check=True,
        )  # noqa: S603


#: Recipes whose peak memory exceeds the LARGE (16 GB) export container. The artifact-build
#: construct reads this to pick 2XLARGE for a job that stages such a model.
HEAVY_RECIPES: frozenset[str] = frozenset({"decider-onnx-q8"})


def requirements_for(recipe: str) -> str:
    return EXPORT_REQUIREMENTS.get(recipe, "scripts/requirements-audio-export.txt")


RECIPES: dict[str, Callable[[pathlib.Path, pathlib.Path], None]] = {
    "wav2vec2-ctc-onnx-int8": export_wav2vec2_ctc_int8,
    "whisper-ct2-int8": export_whisper_ct2_int8,
    "decider-onnx-q8": export_decider_onnx_q8,
    "qwen-lora-gguf": export_qwen_lora_gguf,
}


def run(recipe: str, src: pathlib.Path, out: pathlib.Path) -> None:
    """Run one recipe into the output directory, refusing an unknown id rather than guessing."""
    try:
        fn = RECIPES[recipe]
    except KeyError:
        msg = f"unknown export recipe {recipe!r}; known: {sorted(RECIPES)}"
        raise ValueError(msg) from None
    out.mkdir(parents=True, exist_ok=True)
    fn(src, out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", choices=sorted(RECIPES))
    parser.add_argument("--src", required=True, type=pathlib.Path)
    parser.add_argument(
        "--out", required=True, type=pathlib.Path, help="output directory"
    )
    args = parser.parse_args()
    run(args.recipe, args.src, args.out)
    for path in sorted(args.out.iterdir()):
        print(f"wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
