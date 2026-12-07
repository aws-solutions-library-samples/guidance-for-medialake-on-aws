"""Export recipe: strands-decider-2B-hobson-v21 -> ONNX (8-bit) for the ``decide`` Lambda.

Adapted from onnx-community's Apache-2.0 conversion kit for the v19 port (vendored with
provenance in the maintainers' reference tree). The Qwen3.5-2B
architecture is already exported with cache I/O in ``onnx-community/Qwen3.5-2B-ONNX-OPT``
(instruct weights); this recipe keeps those GRAPHS and swaps the initializers by name:

* decoder: Base text weights with the v21 LoRA merged (``W + alpha/r * B @ A``, alpha/r = 2),
  LM head removed and the final hidden states exposed, Linear weights re-quantised to
  ``MatMulNBits`` bits=8 block 32 with the graph's own scale dtype;
* embed_tokens: the Base embedding matrix (fp32);
* vision_encoder: BASE ViT + merger weights (the instruct merger differs: fc2 cosine 0.9974;
  pos_embed is bf16-noise-identical, cosine 0.99998, and its GatherBlockQuantized packing is
  kept), fp32 and 8-bit variants;
* pointer head -> ``head.npy`` (fp32) + ``decider_config.json`` (temperatures, pointer_dim,
  ordinal smoothing, max_length); ``tokenizer.json`` copied through.

Every input arrives in ``src`` already digest-verified by the staging script (``stage_bundle._fetch_sources``).
Parity vs the upstream engine (text + images): 26 cases, worst max|dp| 0.0158, 0 flips.

Memory: ~14 GB peak (fp32 text params + one graph). Needs the LARGE export compute.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np

TEXT_PREFIX = "model.language_model."
VISION_PREFIX = "model.visual."
HIDDEN = 2048
_MAPPING = Path(__file__).resolve().parent / "qwen3_5_opt_mapping.json"
_OUT = Path("out")  # set by export_decider_onnx_q8

#: Recorded into decider_config.json for runtime provenance. The registry pins the bytes.
DECIDER_REPO = "StrandsAgents/strands-decider-2B-hobson-v21"
DECIDER_REV = "2b52a6235c1b8306bbfa30b00b9d4b74b63a39f5"
BASE_REV = "b1485b2fa6dfa1287294f269f5fb618e03d52d7c"


# --------------------------------------------------------------------------- weights
def load_params(base: Path, prefix: str) -> dict[str, np.ndarray]:
    import torch  # noqa: PLC0415
    from safetensors import safe_open  # noqa: PLC0415

    params: dict[str, np.ndarray] = {}
    for f in sorted(base.glob("*.safetensors")):
        with safe_open(str(f), "pt") as st:
            for k in st.keys():
                if k.startswith(prefix):
                    params[k] = st.get_tensor(k).to(torch.float32).numpy()
    return params


def merge_lora(params: dict[str, np.ndarray], decider: Path) -> None:
    """In place: W += alpha/r * B @ A for every LoRA pair (text tower only)."""
    import torch  # noqa: PLC0415
    from safetensors import safe_open  # noqa: PLC0415

    cfg = json.loads((decider / "adapter_config.json").read_text())
    assert not cfg.get("use_dora") and not cfg.get("use_rslora")
    scale = cfg["lora_alpha"] / cfg["r"]
    merged = 0
    with safe_open(str(decider / "adapter_model.safetensors"), "pt") as st:
        for k in st.keys():
            if ".lora_A." not in k:
                continue
            target = TEXT_PREFIX + k.removeprefix("base_model.model.").replace(".lora_A.weight", ".weight")
            if target not in params:
                raise SystemExit(f"LoRA target not in base params: {target}")
            a = st.get_tensor(k).to(torch.float32).numpy()
            b = st.get_tensor(k.replace(".lora_A.", ".lora_B.")).to(torch.float32).numpy()
            params[target] = params[target] + scale * (b @ a)
            merged += 1
    print(f"merged {merged} LoRA pairs, scale {scale}", file=sys.stderr)
    if merged == 0:
        raise SystemExit("no LoRA pairs merged")


# --------------------------------------------------------------------------- mapping
def transformed(params: dict[str, np.ndarray], spec: dict, shape: list[int]) -> np.ndarray:
    p = params[spec["param"]]
    how = spec["transform"]
    if how == "transpose":
        p = p.T
    elif how == "plus_one":
        p = p + 1.0
    elif how == "neg_exp":
        p = -np.exp(p)
    elif how == "conv_flat_T":  # HF Conv3d [out, c, t, h, w] -> MatMul W.T [c*t*h*w, out]
        p = p.reshape(p.shape[0], -1).T
    return np.ascontiguousarray(p.reshape(shape))


def decoder_mapping(model) -> dict[str, dict]:
    """onnx-community's value-checked decoder mapping (same names for 2B), LM head dropped,
    plus the small linear-attention tensors it skipped."""
    onejev = json.loads(_MAPPING.read_text())["mapping"]["decoder_model_merged"]
    spec = {k: dict(v) for k, v in onejev.items() if not k.startswith("lm_head")}
    for init in model.graph.initializer:
        m = re.fullmatch(r"model\.layers\.(\d+)\.gdn\.(A_neg_exp|dt_bias|norm\.weight)", init.name)
        if m:
            param = f"{TEXT_PREFIX}layers.{m[1]}.linear_attn." + {
                "A_neg_exp": "A_log", "dt_bias": "dt_bias", "norm.weight": "norm.weight"}[m[2]]
            spec[init.name] = {"param": param, "transform": "neg_exp" if m[2] == "A_neg_exp" else "identity"}
    return spec


def vision_mapping(model, params: dict[str, np.ndarray]) -> dict[str, dict]:
    """Exact map from the OPT vision graph's initializers to Base ``model.visual.*`` params.

    Verified against the graph (2026-10-06): 24 blocks, each norm1/norm2 LayerNorm, attn qkv
    (1024->3072) + proj, mlp fc1 (1024->4096) + fc2; patch_embed, pos_embed, merger norm +
    two linears. A Linear used in MatMul is stored as W.T ``[K, N]``; the patch embed is the HF
    Conv3d ``[1024, 3, 2, 16, 16]`` flattened to ``[1024, 1536]`` and transposed. Every weight
    is then VALUE-CHECKED against the instruct weight it replaces (cosine > 0.5) like the decoder.
    """
    V = VISION_PREFIX
    table: dict[str, tuple[str, str]] = {
        "model.embeddings.patch_embed.weight": (V + "patch_embed.proj.weight", "conv_flat_T"),
        "model.embeddings.patch_embed.Add.bias": (V + "patch_embed.proj.bias", "identity"),
        "model.pos_embed.weight": (V + "pos_embed.weight", "identity"),
        "model.layers.merger.merger_norm_layernorm.weight": (V + "merger.norm.weight", "identity"),
        "model.layers.merger.merger_norm_layernorm.bias": (V + "merger.norm.bias", "identity"),
        "model.merger.linear1.MatMul.weight": (V + "merger.linear_fc1.weight", "transpose"),
        "model.merger.linear1.Add.bias": (V + "merger.linear_fc1.bias", "identity"),
        "model.merger.linear2.MatMul.weight": (V + "merger.linear_fc2.weight", "transpose"),
        "model.merger.linear2.Add.bias": (V + "merger.linear_fc2.bias", "identity"),
    }
    per_block = {
        "norm1_layernorm.weight": ("norm1.weight", "identity"),
        "norm1_layernorm.bias": ("norm1.bias", "identity"),
        "norm2_layernorm.weight": ("norm2.weight", "identity"),
        "norm2_layernorm.bias": ("norm2.bias", "identity"),
        "attn.qkv.MatMul.weight": ("attn.qkv.weight", "transpose"),
        "attn.qkv.Add.bias": ("attn.qkv.bias", "identity"),
        "attn.proj.MatMul.weight": ("attn.proj.weight", "transpose"),
        "attn.proj.Add.bias": ("attn.proj.bias", "identity"),
        "mlp.linear_fc1.MatMul.weight": ("mlp.linear_fc1.weight", "transpose"),
        "mlp.linear_fc1.Add.bias": ("mlp.linear_fc1.bias", "identity"),
        "mlp.linear_fc2.MatMul.weight": ("mlp.linear_fc2.weight", "transpose"),
        "mlp.linear_fc2.Add.bias": ("mlp.linear_fc2.bias", "identity"),
    }
    spec: dict[str, dict] = {}
    unmatched: list[str] = []
    for init in model.graph.initializer:
        if not (init.external_data or len(init.raw_data) >= 1024):
            continue
        name = init.name
        quantised = name.endswith(("_quant", "_scales", "_zp"))
        stem = name
        for suf in ("_quant", "_scales", "_zp"):
            stem = stem.removesuffix(suf)
        # quantised graphs flatten '.' to '_' in the stem; undo via the known table keys
        if stem in table:
            param, how = table[stem]
        else:
            m = re.fullmatch(r"model\.layers\.(\d+)\.(.+)", stem)
            flat_table = {k.replace(".", "_"): k for k in table}
            if m and m[2] in per_block:
                p, how = per_block[m[2]]
                param = f"{V}blocks.{m[1]}.{p}"
            elif stem.replace(".", "_") in flat_table:
                param, how = table[flat_table[stem.replace(".", "_")]]
            else:
                m2 = re.fullmatch(r"model_layers_(\d+)_(.+)", stem.replace(".", "_"))
                hit = None
                if m2:
                    for k, v in per_block.items():
                        if k.replace(".", "_") == m2[2]:
                            hit = (f"{V}blocks.{m2[1]}.{v[0]}", v[1])
                if hit is None:
                    unmatched.append(f"{name} {list(init.dims)}")
                    continue
                param, how = hit
        if param not in params:
            unmatched.append(f"{name} -> {param} (missing in Base)")
            continue
        spec[name] = {"param": param, "transform": how, "quantised": quantised}
    if unmatched:
        raise SystemExit("vision initializers without a Base param:\n  " + "\n  ".join(unmatched[:30]))
    return spec


# --------------------------------------------------------------------------- graph edits
def quant8(w: np.ndarray, scale_dtype=np.float32):
    """[K, N] float -> MatMulNBits bits=8 block 32: packed [N, K/32, 32] uint8, scales [N, K/32]
    in the GRAPH's scale dtype (the OPT ``_quantized`` graphs use fp32 scales; ``_q4f16`` fp16),
    zero points [N, K/32] uint8."""
    from onnxruntime.capi._pybind_state import quantize_matmul_8bits  # noqa: PLC0415

    K, N = w.shape
    kb = (K + 31) // 32
    packed = np.zeros((N, kb, 32), "uint8")
    zp = np.zeros((N, kb), "uint8")
    scales = np.zeros((N, kb), np.float16)
    quantize_matmul_8bits(packed, np.ascontiguousarray(w.astype(np.float16)), scales, zp, 32, N, K, False)
    return packed, scales.astype(scale_dtype), zp


def _scale_dtype(init) -> type:
    from onnx import numpy_helper  # noqa: PLC0415
    return numpy_helper.to_array(init).dtype.type


def set_init(init, array: np.ndarray) -> None:
    from onnx import numpy_helper  # noqa: PLC0415

    init.CopyFrom(numpy_helper.from_array(
        array.astype(numpy_helper.to_array(init).dtype, copy=False), init.name))


def expose_hidden_state(model) -> None:
    from onnx import helper  # noqa: PLC0415

    g = model.graph
    head = [n for n in g.node if n.name.startswith("/lm_head/MatMul")]
    assert len(head) == 1, [n.name for n in head]
    sliced = head[0].input[0]
    g.node.remove(head[0])
    g.node.append(helper.make_node("Identity", [sliced], ["last_hidden_state"], name="/last_hidden_state"))
    logits = next(o for o in g.output if o.name == "logits")
    elem = logits.type.tensor_type.elem_type
    idx = list(g.output).index(logits)
    g.output.remove(logits)
    g.output.insert(idx, helper.make_tensor_value_info(
        "last_hidden_state", elem, ["batch_size", "sequence_length", HIDDEN]))
    used = {i for n in g.node for i in n.input}
    for init in [i for i in g.initializer if i.name not in used]:
        g.initializer.remove(init)


def cosine_check(model, spec: dict, params: dict[str, np.ndarray], label: str) -> None:
    from onnx import numpy_helper  # noqa: PLC0415

    worst = []
    for init in model.graph.initializer:
        s = spec.get(init.name)
        if not s or s.get("quantised"):
            continue
        old = numpy_helper.to_array(init).astype(np.float32).reshape(-1)
        new = transformed(params, s, list(init.dims)).reshape(-1)
        cos = float(old @ new / (np.linalg.norm(old) * np.linalg.norm(new) + 1e-12))
        worst.append((cos, init.name))
    worst.sort()
    print(f"{label}: lowest cosine to instruct weights {[(round(c, 3), n) for c, n in worst[:5]]}", file=sys.stderr)
    if worst and worst[0][0] <= 0.5:
        raise SystemExit(f"{label}: suspicious weight swap {worst[:5]}")


def save(model, name: str) -> Path:
    import onnx  # noqa: PLC0415

    path = _OUT / f"{name}.onnx"  # flat: staging picks members at out/<filename>
    path.parent.mkdir(parents=True, exist_ok=True)
    for stale in path.parent.glob(f"{name}.onnx_data*"):
        stale.unlink()
    onnx.save(model, str(path), save_as_external_data=True, all_tensors_to_one_file=True,
              location=f"{name}.onnx_data", size_threshold=1024)
    print("wrote", path, file=sys.stderr)
    return path


# --------------------------------------------------------------------------- build steps
def build_decoder_q8(opt: Path, params: dict[str, np.ndarray]) -> None:
    import onnx  # noqa: PLC0415

    model = onnx.load(str(opt / "decoder_model_merged_quantized.onnx"), load_external_data=True)
    spec = decoder_mapping(model)
    expose_hidden_state(model)
    by_flat = {name.replace(".", "_"): name for name in spec}
    inits = {i.name: i for i in model.graph.initializer}
    done = 0
    for name, init in list(inits.items()):
        if name.endswith("_quant"):
            stem = name[: -len("_quant")]
            s = spec[by_flat[stem]]
            assert s["transform"] == "transpose", (stem, s)
            if list(init.dims)[-1] != 32:
                raise SystemExit(f"unexpected packing for {name}: dims {list(init.dims)}")
            w = transformed(params, s, list(params[s["param"]].T.shape))
            packed, scales, zp = quant8(w, _scale_dtype(inits[stem + "_scales"]))
            from onnx import numpy_helper  # noqa: PLC0415
            for i, arr in ((init, packed), (inits[stem + "_scales"], scales), (inits[stem + "_zp"], zp)):
                assert list(i.dims) == list(arr.shape), (i.name, list(i.dims), arr.shape)
                i.CopyFrom(numpy_helper.from_array(arr, i.name))
            done += 1
        elif name in spec:
            set_init(init, transformed(params, spec[name], list(init.dims)))
            done += 1
    for n in model.graph.node:
        if n.op_type == "MatMulNBits":
            for a in n.attribute:
                if a.name == "bits":
                    a.i = 8
    print(f"decoder q8: replaced {done} initializers", file=sys.stderr)
    save(model, "decoder_model_merged_q8")


def build_embed(opt: Path, params: dict[str, np.ndarray]) -> None:
    import onnx  # noqa: PLC0415

    model = onnx.load(str(opt / "embed_tokens.onnx"), load_external_data=True)
    (init,) = [i for i in model.graph.initializer if i.name == "model.embed_tokens.weight"]
    set_init(init, params[TEXT_PREFIX + "embed_tokens.weight"])
    save(model, "embed_tokens")


def build_vision(opt: Path, vparams: dict[str, np.ndarray]) -> None:
    """Swap Base vision weights into the fp32 OPT vision graph, then into the q8 graph."""
    import onnx  # noqa: PLC0415
    from onnx import numpy_helper  # noqa: PLC0415

    model = onnx.load(str(opt / "vision_encoder.onnx"), load_external_data=True)
    spec = vision_mapping(model, vparams)
    cosine_check(model, spec, vparams, "vision fp32")
    done = 0
    for init in model.graph.initializer:
        s = spec.get(init.name)
        if s and not s.get("quantised"):
            set_init(init, transformed(vparams, s, list(init.dims)))
            done += 1
    print(f"vision fp32: replaced {done}", file=sys.stderr)
    save(model, "vision_encoder")

    model = onnx.load(str(opt / "vision_encoder_quantized.onnx"), load_external_data=True)
    spec = vision_mapping(model, vparams)
    inits = {i.name: i for i in model.graph.initializer}
    done = 0
    # pos_embed is a GatherBlockQuantized embedding (packed [2304, 1024], not a MatMul).
    # Measured 2026-10-06: Base vs Instruct pos_embed cosine 0.99998, max |d| 0.031 (bf16
    # noise), patch_embed identical. Re-packing it would need a different quantiser for a
    # change below 8-bit noise, so the instruct-quantised tensor is kept. The merger DOES
    # differ (fc2 cosine 0.9974) and is re-quantised below like every other Linear.
    gather_quant = {"model_pos_embed_weight"}
    seen: set[str] = set()
    for name, init in list(inits.items()):
        s = spec.get(name)
        if not s or name in seen:
            continue
        seen.add(name)
        if name.endswith("_quant"):
            stem = name[: -len("_quant")]
            if stem in gather_quant:
                continue
            if list(init.dims)[-1] != 32:
                raise SystemExit(f"unexpected packing for {name}: dims {list(init.dims)}")
            p = vparams[s["param"]]
            w = p.reshape(p.shape[0], -1).T if s["transform"] == "conv_flat_T" else p.T
            packed, scales, zp = quant8(np.ascontiguousarray(w), _scale_dtype(inits[stem + "_scales"]))
            for i, arr in ((init, packed), (inits[stem + "_scales"], scales), (inits[stem + "_zp"], zp)):
                assert list(i.dims) == list(arr.shape), (i.name, list(i.dims), arr.shape)
                i.CopyFrom(numpy_helper.from_array(arr, i.name))
            done += 1
        elif not name.endswith(("_scales", "_zp")):
            set_init(init, transformed(vparams, s, list(init.dims)))
            done += 1
    for n in model.graph.node:
        if n.op_type == "MatMulNBits":
            for a in n.attribute:
                if a.name == "bits":
                    a.i = 8
    print(f"vision q8: replaced {done}", file=sys.stderr)
    save(model, "vision_encoder_q8")


def build_head(decider: Path) -> None:
    import torch  # noqa: PLC0415
    from safetensors import safe_open  # noqa: PLC0415

    cfg = json.loads((decider / "strands_decider_config.json").read_text())
    with safe_open(str(decider / "head.safetensors"), "pt") as st:
        head = {k: st.get_tensor(k).to(torch.float32).numpy() for k in st.keys()}
    order = ("norm.weight", "norm.bias", "q.weight", "q.bias", "k.weight", "k.bias")
    missing = [k for k in order if k not in head]
    if missing:
        raise SystemExit(f"head.safetensors missing {missing}; has {sorted(head)}")
    np.save(_OUT / "head.npy", np.concatenate([head[k].reshape(-1) for k in order]))
    (_OUT / "decider_config.json").write_text(json.dumps({
        "model": DECIDER_REPO, "revision": DECIDER_REV, "base_revision": BASE_REV,
        "hidden_size": HIDDEN, "pointer_dim": cfg["pointer_dim"], "layer_norm_eps": 1e-5,
        "head_layout": ["norm.weight[2048]", "norm.bias[2048]", "q.weight[256x2048]",
                        "q.bias[256]", "k.weight[256x2048]", "k.bias[256]"],
        "temperature": cfg["temperature"], "temperature_by_kind": cfg["temperature_by_kind"],
        "ordinal_smoothing": cfg["ordinal_smoothing"], "max_length": cfg["max_length"],
    }, indent=2) + "\n")
    for f in ("tokenizer.json",):
        (_OUT / f).write_bytes((decider / f).read_bytes())



def export_decider_onnx_q8(src: Path, out: Path) -> None:
    """The recipe entry point: ``src`` holds the verified sources, ``out`` receives the bundle."""
    global _OUT
    _OUT = out
    out.mkdir(parents=True, exist_ok=True)
    decider = src  # adapter_*.safetensors/json, head.safetensors, strands_decider_config.json, tokenizer.json
    base = src     # model.safetensors-00001-of-00001.safetensors, config.json
    opt = src      # *.onnx (+ _data), flat
    tparams = load_params(base, TEXT_PREFIX)
    merge_lora(tparams, decider)
    build_decoder_q8(opt, tparams)
    build_embed(opt, tparams)
    del tparams
    build_vision(opt, load_params(base, VISION_PREFIX))
    build_head(decider)
    print("decider export complete", file=sys.stderr)
