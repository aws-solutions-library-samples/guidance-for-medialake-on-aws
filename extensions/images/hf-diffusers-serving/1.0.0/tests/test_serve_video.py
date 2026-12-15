"""Tests for the video side of the hf-diffusers-serving server (``diffusers-video-async``).

Without a GPU: the video allowlists equal the vetting profile's, the Wan and LTX-2 model
indexes pass the checks and a foreign one does not, a request is validated and capped before
any S3 call or GPU work, and ``result.json`` carries what the worker's contract adapter reads.
Only a GPU endpoint shows that the pinned diffusers loads these models and what they draw.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import sys
import types
from typing import Any

import pytest
from PIL import Image

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[4]
GB = 10**9


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mod = _load("hf_diffusers_serve_video", HERE.parent / "src" / "serve.py")
vetting = _load("hub_vetting_for_video", REPO / "scripts" / "model_runtime" / "hub_vetting.py")

WAN_TI2V_INDEX = {
    "_class_name": "WanPipeline",
    "boundary_ratio": None,
    "expand_timesteps": True,
    "scheduler": ["diffusers", "UniPCMultistepScheduler"],
    "text_encoder": ["transformers", "UMT5EncoderModel"],
    "tokenizer": ["transformers", "T5TokenizerFast"],
    "transformer": ["diffusers", "WanTransformer3DModel"],
    "transformer_2": [None, None],
    "vae": ["diffusers", "AutoencoderKLWan"],
}
WAN_A14B_INDEX = {k: v for k, v in WAN_TI2V_INDEX.items() if k != "expand_timesteps"} | {
    "boundary_ratio": 0.875,
    "transformer_2": ["diffusers", "WanTransformer3DModel"],
}
LTX2_INDEX = {
    "_class_name": "LTX2Pipeline",
    "audio_vae": ["diffusers", "AutoencoderKLLTX2Audio"],
    "connectors": ["ltx2", "LTX2TextConnectors"],
    "scheduler": ["diffusers", "FlowMatchEulerDiscreteScheduler"],
    "text_encoder": ["transformers", "Gemma3ForConditionalGeneration"],
    "tokenizer": ["transformers", "GemmaTokenizerFast"],
    "transformer": ["diffusers", "LTX2VideoTransformer3DModel"],
    "vae": ["diffusers", "AutoencoderKLLTX2Video"],
    "vocoder": ["ltx2", "LTX2Vocoder"],
}


def _model_dir(tmp_path: pathlib.Path, index: dict) -> pathlib.Path:
    (tmp_path / "model_index.json").write_text(json.dumps(index))
    return tmp_path


# ─── Allowlist ─────────────────────────────────────────────────────────────


def test_the_video_allowlists_equal_the_vetting_profile() -> None:
    prof = vetting.DIFFUSERS_VIDEO_ASYNC
    assert mod.VIDEO_PIPELINES == prof.diffusers_pipelines
    assert mod.VIDEO_COMPONENTS == prof.diffusers_components
    assert mod.PIPELINE_SETTINGS == vetting.DIFFUSERS_PIPELINE_SETTINGS
    assert mod.NUMERIC_SETTINGS == vetting.DIFFUSERS_NUMERIC_SETTINGS
    assert (mod.VIDEO_HEADROOM_RATIO, mod.VIDEO_HEADROOM_MIN_BYTES) == (
        prof.headroom_ratio,
        prof.headroom_min_bytes,
    )


def test_no_pipeline_is_both_image_and_video() -> None:
    assert not mod.ALLOWED_PIPELINES & mod.VIDEO_PIPELINES
    assert set(mod.I2V) == set(mod.VIDEO_PIPELINES)
    assert mod.TEXT_TO_VIDEO <= mod.VIDEO_PIPELINES


@pytest.mark.parametrize(
    ("index", "family"),
    [(WAN_TI2V_INDEX, "wan-ti2v"), (WAN_A14B_INDEX, "wan-a14b"), (LTX2_INDEX, "ltx2")],
)
def test_the_video_indexes_pass_and_name_their_family(tmp_path, index, family) -> None:
    pipeline, _ = mod.check_model_dir(_model_dir(tmp_path, index))
    assert mod.video_family_of(pipeline, tmp_path).name == family


def test_a_video_pipeline_takes_only_video_components(tmp_path) -> None:
    bad = WAN_TI2V_INDEX | {"vae": ["diffusers", "AutoencoderKL"]}
    with pytest.raises(mod.ModelRefused, match="not allowlisted"):
        mod.check_model_dir(_model_dir(tmp_path, bad))


def test_an_image_pipeline_takes_no_video_component(tmp_path) -> None:
    bad = {
        "_class_name": "FluxPipeline",
        "transformer": ["diffusers", "WanTransformer3DModel"],
    }
    with pytest.raises(mod.ModelRefused, match="not allowlisted"):
        mod.check_model_dir(_model_dir(tmp_path, bad))


def test_a_boundary_ratio_must_be_a_number(tmp_path) -> None:
    with pytest.raises(mod.ModelRefused, match="not a number"):
        mod.check_model_dir(_model_dir(tmp_path, WAN_A14B_INDEX | {"boundary_ratio": ["x", "Y"]}))


def test_vetting_accepts_the_same_indexes() -> None:
    prof = vetting.DIFFUSERS_VIDEO_ASYNC
    for index in (WAN_TI2V_INDEX, WAN_A14B_INDEX, LTX2_INDEX):
        assert vetting.check_diffusers_index(json.dumps(index).encode(), prof) == []
    bad = json.dumps(WAN_A14B_INDEX | {"boundary_ratio": "x"}).encode()
    assert vetting.check_diffusers_index(bad, prof)


# ─── Requests ──────────────────────────────────────────────────────────────


class FakeS3:
    def __init__(self, objects: dict[str, bytes] | None = None):
        self.objects = dict(objects or {})
        self.puts: list[tuple[str, str, str]] = []

    def head_object(self, Bucket: str, Key: str) -> dict:
        return {"ContentLength": len(self.objects[f"{Bucket}/{Key}"])}

    def get_object(self, Bucket: str, Key: str) -> dict:
        return {"Body": io.BytesIO(self.objects[f"{Bucket}/{Key}"])}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.objects[f"{Bucket}/{Key}"] = Body
        self.puts.append((Bucket, Key, ContentType))


class FakeTorch:
    class Generator:
        def __init__(self, device: str = "cpu"):
            self.device = device

        def manual_seed(self, seed: int):
            self.seed = seed
            return self


class _Audio:
    def float(self):
        return self

    def cpu(self):
        return self


class _Frames:
    """Enough of an ndarray for the handler: len, shape, indexing."""

    def __init__(self, n: int, h: int, w: int):
        self.n, self.shape = n, (n, h, w, 3)

    def __len__(self) -> int:
        return self.n


class FakePipe:
    def __init__(self, audio: bool = False):
        self.calls: list[dict[str, Any]] = []
        self.audio = audio
        self.vocoder = types.SimpleNamespace(
            config=types.SimpleNamespace(output_sampling_rate=24000)
        )

    def __call__(self, **kwargs: Any):
        self.calls.append(kwargs)
        frames = _Frames(kwargs["num_frames"], kwargs["height"], kwargs["width"])
        if self.audio:
            return ([frames], [_Audio()])
        return ([frames],)


@pytest.fixture
def s3(monkeypatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(mod, "s3", fake)
    encoded: list[tuple] = []

    def fake_encode(frames, fps, path, audio=None, audio_rate=None):
        encoded.append((len(frames), fps, audio is not None, audio_rate))
        pathlib.Path(path).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)

    monkeypatch.setattr(mod, "encode_mp4", fake_encode)
    fake.encoded = encoded  # type: ignore[attr-defined]
    return fake


def _engine(family: str = "wan-ti2v", pipeline: str = "WanPipeline", audio: bool = False) -> Any:
    text = FakePipe(audio) if pipeline in mod.TEXT_TO_VIDEO else None
    return mod.Engine(pipeline, text, FakePipe(audio), FakeTorch, "gpu", mod.VIDEO_FAMILIES[family])


_DROP = object()


def _body(**over: Any) -> bytes:
    req: dict[str, Any] = {
        "schema": mod.VIDEO_REQUEST_SCHEMA,
        "jobId": "job-1",
        "input": {"prompt": "a lighthouse at dusk"},
        "options": {"seed": 7},
        "output": {"resultPrefix": "s3://out-bucket/async-output/results/job-1/"},
    }
    for path, value in over.items():
        node = req
        *parents, leaf = path.split("__")
        for p in parents:
            node = node[p]
        if value is _DROP:
            node.pop(leaf, None)
        else:
            node[leaf] = value
    return json.dumps(req).encode()


def test_text_to_video_uses_the_family_defaults_and_writes_the_mp4_and_result(s3) -> None:
    engine = _engine()
    ack = mod.handle_invocation(_body(), engine)
    assert ack["resultUri"] == "s3://out-bucket/async-output/results/job-1/result.json"
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    assert result["schema"] == "video.diffusers-result.v1"
    assert result["task"] == "text-to-video" and result["family"] == "wan-ti2v"
    video = result["video"]
    assert (video["width"], video["height"], video["frames"], video["fps"]) == (1280, 704, 121, 24)
    assert video["contentType"] == "video/mp4" and video["hasAudio"] is False
    assert video["durationSeconds"] == round(121 / 24, 3) and len(video["sha256"]) == 64
    assert video["uri"] == "s3://out-bucket/async-output/results/job-1/video.mp4"
    assert set(result["hardware"]) == {"gpuName", "gpuCount", "gpuMemoryBytes", "hostMemoryBytes"}
    assert ("out-bucket", "async-output/results/job-1/video.mp4", "video/mp4") in s3.puts
    call = engine.text_pipe.calls[0]
    assert call["guidance_scale"] == 5.0 and call["num_inference_steps"] == 50
    assert call["output_type"] == "np" and call["generator"].seed == 7
    assert "guidance_scale_2" not in call and call["negative_prompt"]
    assert s3.encoded == [(121, 24, False, None)]


def test_wan_a14b_passes_both_guidance_scales_and_defaults_to_480p(s3) -> None:
    engine = _engine("wan-a14b")
    mod.handle_invocation(_body(), engine)
    call = engine.text_pipe.calls[0]
    assert (call["width"], call["height"], call["num_frames"]) == (832, 480, 81)
    assert (call["guidance_scale"], call["guidance_scale_2"]) == (4.0, 3.0)


def test_ltx2_sets_the_frame_rate_and_legacy_guidance_and_keeps_the_audio(s3) -> None:
    engine = _engine("ltx2", "LTX2Pipeline", audio=True)
    mod.handle_invocation(_body(), engine)
    call = engine.text_pipe.calls[0]
    assert call["frame_rate"] == 24.0 and call["stg_scale"] == 0.0
    assert call["use_cross_timestep"] is False
    assert (call["width"], call["height"], call["num_frames"]) == (768, 512, 121)
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    assert result["video"]["hasAudio"] is True
    assert s3.encoded == [(121, 24, True, 24000)]


LTX25_INDEX = LTX2_INDEX | {
    "tokenizer": ["transformers", "GemmaTokenizer"],
    "diffusion_decoder": ["diffusers", "LTX2VideoDiffusionDecoderModel"],
    "text_encoder": ["transformers", "Gemma4UnifiedForConditionalGeneration"],
    "prompt_enhancer": ["transformers", "Gemma4ForConditionalGeneration"],
    "processor": ["transformers", "Gemma4Processor"],
    "duration_head": ["ltx2", "LTX2DurationHead"],
    "vocoder": ["ltx2", "LTX2VocoderWithBWE"],
}


def test_an_ltx25_index_passes_and_a_duration_head_names_the_ltx25_family(tmp_path) -> None:
    model = _model_dir(tmp_path, LTX25_INDEX)
    pipeline, components = mod.check_model_dir(model)
    assert ("transformers", "Gemma4UnifiedForConditionalGeneration") in components.values()
    assert mod.video_family_of(pipeline, model).name == "ltx2"  # no duration_head/ folder yet
    (model / "duration_head").mkdir()
    assert mod.video_family_of(pipeline, model).name == "ltx2-5"
    prof = vetting.DIFFUSERS_VIDEO_ASYNC
    assert vetting.check_diffusers_index(json.dumps(LTX25_INDEX).encode(), prof) == []


def test_ltx25_runs_its_distilled_sigmas_unguided_and_refuses_a_step_count(s3, monkeypatch) -> None:
    utils = types.ModuleType("diffusers.pipelines.ltx2.utils")
    utils.DISTILLED_SIGMA_VALUES = [1.0, 0.5, 0.25]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "diffusers.pipelines.ltx2.utils", utils)
    engine = _engine("ltx2-5", "LTX2Pipeline", audio=True)
    mod.handle_invocation(_body(), engine)
    call = engine.text_pipe.calls[0]
    assert call["sigmas"] == [1.0, 0.5, 0.25] and call["guidance_scale"] == 1.0
    assert call["audio_guidance_scale"] == 1.0 and call["frame_rate"] == 24.0
    assert "stg_scale" not in call and "use_cross_timestep" not in call
    assert (call["width"], call["height"], call["num_frames"]) == (768, 512, 121)
    with pytest.raises(mod.ContractError, match="fixed distilled schedule"):
        mod.handle_invocation(_body(options__steps=20), engine)


def test_sizes_round_down_and_frames_snap_to_the_family_step(s3) -> None:
    engine = _engine()
    mod.handle_invocation(
        _body(options__width=720, options__height=432, options__numFrames=50, options__steps=20),
        engine,
    )
    call = engine.text_pipe.calls[0]
    assert (call["width"], call["height"], call["num_frames"]) == (704, 416, 49)
    ltx = _engine("ltx2", "LTX2Pipeline")
    mod.handle_invocation(_body(options__numFrames=50, options__steps=10), ltx)
    assert ltx.text_pipe.calls[0]["num_frames"] == 49


def test_a_duration_gives_the_frame_count_at_the_fps(s3) -> None:
    engine = _engine("wan-a14b")
    mod.handle_invocation(_body(options__durationSeconds=3, options__fps=16), engine)
    assert engine.text_pipe.calls[0]["num_frames"] == 45  # 48 frames, snapped to 4k + 1


def test_image_to_video_reads_the_source_and_fits_its_aspect(s3) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), (255, 0, 0)).save(buf, format="PNG")
    s3.objects["in-bucket/src.png"] = buf.getvalue()
    engine = _engine()
    mod.handle_invocation(
        _body(input__imageUri="s3://in-bucket/src.png", options__steps=20), engine
    )
    call = engine.img2img_pipe.calls[0]
    assert not engine.text_pipe.calls
    assert call["image"].size == (call["width"], call["height"])
    assert call["width"] % 32 == 0 and call["height"] % 32 == 0
    assert abs(call["width"] / call["height"] - 1.5) < 0.1
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    assert result["task"] == "image-to-video"


def test_an_image_to_video_only_pipeline_needs_an_image(s3) -> None:
    engine = _engine("wan-a14b", "WanImageToVideoPipeline")
    with pytest.raises(mod.ContractError, match="imageUri"):
        mod.handle_invocation(_body(), engine)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"schema": "image.diffusers-request.v1"}, "request.schema"),
        ({"input__prompt": ""}, "input.prompt"),
        ({"options__numFrames": 200}, "numFrames"),
        ({"options__numFrames": 4}, "numFrames"),
        ({"options__fps": 60}, "fps"),
        ({"options__width": 2048, "options__height": 704}, "width"),
        ({"options__width": 1000, "options__height": 704}, "multiple of 16"),
        ({"options__width": 640}, "go together"),
        ({"options__steps": 100}, "steps"),
        ({"options__durationSeconds": 30}, "durationSeconds"),
        ({"options__seed": -1}, "seed"),
        ({"output__resultPrefix": "nope"}, "s3://"),
    ],
)
def test_malformed_requests_are_refused_before_any_s3_call(s3, over, message) -> None:
    with pytest.raises(mod.ContractError, match=message):
        mod.handle_invocation(_body(**over), _engine())
    assert not s3.puts


def test_a_request_past_the_work_cap_is_refused_before_the_gpu(s3) -> None:
    engine = _engine()
    with pytest.raises(mod.ContractError, match="units of work"):
        mod.handle_invocation(
            _body(
                options__width=1280, options__height=720, options__numFrames=129, options__steps=60
            ),
            engine,
        )
    assert not engine.text_pipe.calls and not s3.puts


def test_more_frames_than_the_cap_from_a_long_duration_are_refused(s3) -> None:
    with pytest.raises(mod.ContractError, match="frames exceed"):
        mod.handle_invocation(_body(options__durationSeconds=10, options__fps=30), _engine())


def test_the_largest_default_is_inside_the_work_cap() -> None:
    for fam in mod.VIDEO_FAMILIES.values():
        assert fam.frames * fam.width * fam.height * fam.steps <= mod.VIDEO_MAX_WORK
        assert fam.width * fam.height <= mod.VIDEO_MAX_PIXELS
        assert (
            fam.frames <= mod.VIDEO_MAX_FRAMES
            and (fam.frames - fam.frame_offset) % fam.frame_step == 0
        )
        assert fam.width % fam.size_multiple == 0 and fam.height % fam.size_multiple == 0


def test_an_oversized_encoded_video_is_an_error(s3, monkeypatch) -> None:
    monkeypatch.setattr(mod, "MAX_VIDEO_BYTES", 10)
    with pytest.raises(RuntimeError, match="limit"):
        mod.handle_invocation(_body(), _engine())
    assert not s3.puts


def test_an_image_engine_refuses_a_video_request(s3) -> None:
    class Pipe:
        pass

    image_engine = mod.Engine("FluxPipeline", Pipe(), Pipe(), FakeTorch)
    with pytest.raises(mod.ContractError, match="request.schema"):
        mod.handle_invocation(_body(), image_engine)


# ─── Loading ───────────────────────────────────────────────────────────────


def _load_video(monkeypatch, tmp_path, index, gpus, gpu_bytes, host, weights):
    seen: dict = {}

    class Vae:
        def enable_tiling(self):
            seen["tiling"] = True

        def to(self, dtype):
            seen["vae"] = dtype

    class Pipe:
        vae = Vae()

        @classmethod
        def from_pretrained(cls, path, **kw):
            seen.update(kw)
            return cls()

        def to(self, device):
            seen["to"] = device
            return self

        def enable_group_offload(self, **kw):
            seen["offload"] = True

    class Twin(Pipe):
        @classmethod
        def from_pipe(cls, pipe, **kw):
            seen["twin"] = kw
            return cls()

    fake_torch = types.SimpleNamespace(
        bfloat16="bf16",
        float16="f16",
        float32="f32",
        device=lambda d: d,
        cuda=types.SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: gpus,
            get_device_properties=lambda i: types.SimpleNamespace(total_memory=gpu_bytes),
        ),
    )
    fake_diffusers = types.SimpleNamespace(
        WanPipeline=Pipe,
        WanImageToVideoPipeline=Twin,
        LTX2Pipeline=Pipe,
        LTX2ImageToVideoPipeline=Twin,
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "diffusers", fake_diffusers)
    (tmp_path / "model_index.json").write_text(json.dumps(index))
    monkeypatch.setattr(mod, "check_model_dir", lambda d: (index["_class_name"], {}))
    monkeypatch.setattr(mod, "weight_bytes_of", lambda d: weights)
    monkeypatch.setattr(mod, "host_memory_bytes", lambda: host)
    monkeypatch.setattr(mod, "DEVICE", "cuda")
    return mod.Engine.load(tmp_path), seen


def test_wan_ti2v_loads_on_one_l40s_with_tiling_a_float32_vae_and_a_twin(monkeypatch, tmp_path):
    engine, seen = _load_video(monkeypatch, tmp_path, WAN_TI2V_INDEX, 1, 48 * GB, 64 * GB, 34 * GB)
    assert engine.memory_mode == "gpu" and engine.video_family.name == "wan-ti2v"
    assert seen["tiling"] and seen["vae"] == "f32" and seen["to"] == "cuda"
    assert seen["twin"] == {"dtype": "bf16"}
    assert engine.text_pipe is not None and engine.img2img_pipe is not engine.text_pipe


def test_a_14b_model_is_split_across_four_gpus(monkeypatch, tmp_path) -> None:
    engine, seen = _load_video(
        monkeypatch, tmp_path, WAN_A14B_INDEX, 4, 48 * GB, 384 * GB, 126 * GB
    )
    assert engine.memory_mode == "multi-gpu" and seen["device_map"] == "balanced"


def test_ltx2_needs_more_than_one_gpu_for_94_gb_of_weights(monkeypatch, tmp_path) -> None:
    engine, seen = _load_video(monkeypatch, tmp_path, LTX2_INDEX, 4, 48 * GB, 384 * GB, 94 * GB)
    assert engine.memory_mode == "multi-gpu" and engine.video_family.name == "ltx2"
    assert "vae" not in seen


def test_the_video_headroom_is_larger_than_the_image_headroom() -> None:
    # 38 GB fits one 48 GB GPU as an image model (20 % = 7.6 GB) but not as a video model.
    assert mod.plan_memory(38 * GB, 48 * GB, 384 * GB, 4) == "gpu"
    assert (
        mod.plan_memory(
            38 * GB, 48 * GB, 384 * GB, 4, mod.VIDEO_HEADROOM_RATIO, mod.VIDEO_HEADROOM_MIN_BYTES
        )
        == "multi-gpu"
    )


# ─── MiniMax-H3 (a diffusers modular pipeline) ─────────────────────────────

H3_REPO = "MiniMaxAI/MiniMax-H3"


def _h3_component(library: str, cls: str, sub: str) -> list:
    return [
        library,
        cls,
        {
            "type_hint": [library, cls],
            "pretrained_model_name_or_path": H3_REPO,
            "subfolder": sub,
            "variant": None,
            "revision": None,
        },
    ]


H3_INDEX = {
    "_class_name": "MiniMaxH3ModularPipeline",
    "_diffusers_version": "0.36.0.dev0",
    "_blocks_class_name": "MiniMaxH3Blocks",
    **{name: _h3_component(lib, cls, name) for name, (lib, cls) in mod.H3_COMPONENTS.items()},
    "transformer_ref": _h3_component("diffusers", "MiniMaxH3Transformer3DModel", "transformer_ref"),
}


class FakeH3(mod.H3Runner):
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    def __call__(self, kwargs):
        self.calls.append(kwargs)
        return _Frames(kwargs["num_frames"], kwargs["height"], kwargs["width"]), _Audio(), 32000


def _h3_engine() -> Any:
    runner = FakeH3()
    return mod.Engine(
        "MiniMaxH3ModularPipeline",
        runner,
        runner,
        FakeTorch,
        "split-2",
        mod.VIDEO_FAMILIES["minimax-h3"],
    )


def test_the_h3_index_passes_and_names_its_family(tmp_path) -> None:
    pipeline, components = mod.check_model_dir(_model_dir(tmp_path, H3_INDEX))
    assert pipeline == "MiniMaxH3ModularPipeline" and set(components) == set(mod.H3_COMPONENTS)
    assert mod.video_family_of(pipeline, tmp_path).name == "minimax-h3"


@pytest.mark.parametrize(
    "bad",
    [
        {"_blocks_class_name": "SomeOtherBlocks"},
        {"vae": _h3_component("diffusers", "AutoencoderKL", "vae")},
        {"vae": ["diffusers", "AutoencoderKLMiniMaxH3"]},
        {"extra": _h3_component("diffusers", "MiniMaxH3Scheduler", "extra")},
    ],
)
def test_a_modular_index_outside_the_table_is_refused(tmp_path, bad) -> None:
    with pytest.raises(mod.ModelRefused):
        mod.check_model_dir(_model_dir(tmp_path, H3_INDEX | bad))


def test_the_modular_tables_equal_the_vetting_profile() -> None:
    assert mod.MODULAR_BLOCKS == vetting.DIFFUSERS_MODULAR_BLOCKS
    prof = vetting.DIFFUSERS_VIDEO_ASYNC
    assert set(mod.H3_COMPONENTS.values()) | {("diffusers", "MiniMaxH3Scheduler")} <= (
        prof.diffusers_components
    )
    assert vetting.check_diffusers_index(json.dumps(H3_INDEX).encode(), prof) == []
    bad = H3_INDEX | {"_blocks_class_name": "X"}
    assert vetting.check_diffusers_index(json.dumps(bad).encode(), prof)
    wild = H3_INDEX | {"vae": ["diffusers", "AutoencoderKLMiniMaxH3", {"auto_map": "x"}]}
    assert vetting.check_diffusers_index(json.dumps(wild).encode(), prof)


def test_h3_defaults_are_a_5_second_24_fps_clip_at_1280x704_without_guidance(s3) -> None:
    engine = _h3_engine()
    mod.handle_invocation(_body(), engine)
    call = engine.text_pipe.calls[0]
    assert (call["width"], call["height"], call["num_frames"]) == (1280, 704, 124)
    assert call["num_inference_steps"] == 51  # 50 evaluations over 51 sigma points
    assert set(call) == {
        "prompt",
        "height",
        "width",
        "num_frames",
        "num_inference_steps",
        "generator",
    }
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    video = result["video"]
    assert result["family"] == "minimax-h3" and video["hasAudio"] is True
    assert (video["frames"], video["fps"]) == (124, 24)
    assert s3.encoded == [(124, 24, True, 32000)]


def test_h3_frames_round_up_to_17n_plus_5(s3) -> None:
    engine = _h3_engine()
    mod.handle_invocation(_body(options__numFrames=121), engine)
    assert engine.text_pipe.calls[0]["num_frames"] == 124


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"options__numFrames": 100}, "fewer than"),
        ({"options__fps": 16}, "24 fps"),
        ({"options__numFrames": 126}, "round up"),
        ({"options__guidanceScale": 4.0}, "guidance-distilled"),
        ({"input__negativePrompt": "blur"}, "guidance-distilled"),
    ],
)
def test_h3_requests_outside_the_model_are_refused(s3, over, message) -> None:
    with pytest.raises(mod.ContractError, match=message):
        mod.handle_invocation(_body(**over), _h3_engine())


def test_h3_takes_a_first_frame(s3) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), (255, 0, 0)).save(buf, format="PNG")
    s3.objects["in-bucket/src.png"] = buf.getvalue()
    engine = _h3_engine()
    mod.handle_invocation(_body(input__imageUri="s3://in-bucket/src.png"), engine)
    call = engine.text_pipe.calls[0]
    assert call["image"].size == (call["width"], call["height"])
    assert call["width"] % 32 == 0 and call["height"] % 32 == 0


class _Mgr:
    def __init__(self, log):
        self.log = log

    def enable_auto_cpu_offload(self, **kw):
        self.log.append(("offload", kw))


class _Pipeline:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def update_components(self, **kw):
        self.log.append(("update", self.name, sorted(kw)))


def _fake_h3_libs(monkeypatch, log):
    def make(lib, cls):
        class C:
            @classmethod
            def from_pretrained(klass, path, **kw):
                log.append(("load", lib, cls, pathlib.Path(path).name, kw))
                obj = klass()
                obj.enable_tiling = lambda: None
                return obj

        return C

    class Step:
        def init_pipeline(self, path, components_manager=None):
            assert path is None  # nothing is read from a repository
            return _Pipeline(log, "conditioner")

    class Workflow:
        def __init__(self):
            self.sub_blocks = {"text_encoder": Step()}

        def init_pipeline(self, path, components_manager=None):
            assert path is None
            return _Pipeline(log, "rest")

    class Blocks:
        def get_workflow(self, name):
            log.append(("workflow", name))
            return Workflow()

    diffusers = types.SimpleNamespace(
        ComponentsManager=lambda: _Mgr(log),
        MiniMaxH3Blocks=Blocks,
        **{c: make("diffusers", c) for lib, c in mod.H3_COMPONENTS.values() if lib == "diffusers"},
    )
    transformers = types.SimpleNamespace(
        **{
            c: make("transformers", c)
            for lib, c in mod.H3_COMPONENTS.values()
            if lib == "transformers"
        }
    )
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    return diffusers


def _h3_dir(tmp_path):
    for d, size in (("transformer", 66 * GB), ("text_encoder", 67 * GB), ("vae", 10 * GB)):
        (tmp_path / d).mkdir()
        (tmp_path / d / "model.safetensors").write_bytes(b"")
    return tmp_path


def test_h3_loads_each_component_by_name_from_disk_and_splits_across_two_gpus(
    monkeypatch, tmp_path
) -> None:
    log: list = []
    diffusers = _fake_h3_libs(monkeypatch, log)
    monkeypatch.setattr(mod, "weight_bytes_of", lambda d: 144 * GB)
    monkeypatch.setattr(mod, "host_memory_bytes", lambda: 1152 * GB)
    sizes = {"transformer": 66 * GB, "text_encoder": 67 * GB}
    monkeypatch.setattr(
        pathlib.Path,
        "stat",
        lambda self, **k: types.SimpleNamespace(st_size=sizes.get(self.parent.name, 0)),
    )
    monkeypatch.setattr(pathlib.Path, "glob", lambda self, pat: [self / "m.safetensors"])
    monkeypatch.setattr(mod, "DEVICE", "cuda")
    runner, mode = mod.load_h3(tmp_path, "bf16", None, diffusers, 80 * GB, 8)
    assert mode == "split-2" and runner.conditioner is not None
    loads = {e[3]: e for e in log if e[0] == "load"}
    assert set(loads) == set(mod.H3_COMPONENTS)
    assert all(e[4]["local_files_only"] is True for e in loads.values())
    assert loads["transformer"][4]["use_safetensors"] is True
    assert ("workflow", "fl2va") in log and ("workflow", "t2va") in log
    offloads = [e[1]["device"] for e in log if e[0] == "offload"]
    assert offloads == ["cuda:1", "cuda:0"]
    updates = {e[1]: e[2] for e in log if e[0] == "update"}
    assert updates["conditioner"] == ["processor", "text_encoder", "tokenizer"]
    assert "text_encoder" not in updates["rest"] and "transformer" in updates["rest"]


def _recording_pair(label, seen):
    def conditioner(prompt):
        seen.append((label, "conditioner"))
        return "state"

    def rest(**kw):
        seen.append((label, "rest", sorted(kw)))
        return {"videos": ["v"], "audio": [_Audio()], "sampling_rate": 32000}

    return rest, conditioner


def test_h3_runs_text_only_requests_on_the_t2va_workflow() -> None:
    seen: list = []
    runner = mod.H3Runner(*_recording_pair("fl2va", seen), *_recording_pair("t2va", seen))
    runner({"prompt": "a fox", "num_frames": 5, "image": None})
    assert seen[0] == ("t2va", "conditioner") and seen[1][:2] == ("t2va", "rest")
    assert "image" not in seen[1][2]
    seen.clear()
    runner({"prompt": "a fox", "num_frames": 5, "image": "img"})
    assert seen[0] == ("fl2va", "conditioner") and "image" in seen[1][2]


def test_h3_does_not_fit_a_48_gb_gpu(monkeypatch, tmp_path) -> None:
    log: list = []
    diffusers = _fake_h3_libs(monkeypatch, log)
    sizes = {"transformer": 66 * GB, "text_encoder": 67 * GB}
    monkeypatch.setattr(
        pathlib.Path,
        "stat",
        lambda self, **k: types.SimpleNamespace(st_size=sizes.get(self.parent.name, 0)),
    )
    monkeypatch.setattr(pathlib.Path, "glob", lambda self, pat: [self / "m.safetensors"])
    with pytest.raises(mod.ModelTooLarge, match="one GPU"):
        mod.load_h3(tmp_path, "bf16", None, diffusers, 48 * GB, 4)
    assert not [e for e in log if e[0] == "load"]


def test_h3_instance_floor_skips_gpus_that_cannot_hold_a_component() -> None:
    files = [
        ("audio_scheduler/scheduler_config.json", 96),
        ("transformer/diffusion_pytorch_model-1.safetensors", 66_300_000_000),
        ("text_encoder/model-1.safetensors", 66_700_000_000),
        ("vae/diffusion_pytorch_model.safetensors", 10_400_000_000),
    ]
    prof = vetting.DIFFUSERS_VIDEO_ASYNC
    floor = vetting.unsplittable_gpu_floor(files, prof.headroom_min_bytes)
    assert floor == 66_700_000_000 + prof.headroom_min_bytes
    assert prof.plan(144_100_000_000)[1] == "ml.g6e.12xlarge"  # without the floor
    assert prof.plan(144_100_000_000, floor)[:2] == ("multi-gpu", "ml.p4de.24xlarge")
    assert vetting.unsplittable_gpu_floor(files[1:], prof.headroom_min_bytes) == 0


# ─── MiniMax-H3 Turbo (the staged LoRA adapter) ────────────────────────────


class _T:
    """A tensor stand-in: a shape and, for a scalar, a value."""

    def __init__(self, *shape, value=0.0):
        self.shape, self.value = shape, value

    def __float__(self):
        return float(self.value)


def _adapter(alpha_hi=128.0):
    return {
        "norm_out.linear.alpha": _T(value=16.0),
        "norm_out.linear.lora_A.default.weight": _T(16, 5376),
        "norm_out.linear.lora_B.default.weight": _T(10752, 16),
        "transformer_blocks.0.ff.net.2.alpha": _T(value=alpha_hi),
        "transformer_blocks.0.ff.net.2.lora_A.default.weight": _T(128, 14336),
        "transformer_blocks.0.ff.net.2.lora_B.default.weight": _T(5376, 128),
    }


def _fake_safetensors(monkeypatch, tensors):
    st = types.ModuleType("safetensors")
    st_torch = types.ModuleType("safetensors.torch")
    st_torch.load_file = lambda path, device="cpu": dict(tensors)
    st.torch = st_torch
    monkeypatch.setitem(sys.modules, "safetensors", st)
    monkeypatch.setitem(sys.modules, "safetensors.torch", st_torch)


def _stage_lora(model_dir, names=None):
    folder = model_dir / mod.H3_LORA_DIR
    folder.mkdir()
    for name in names or [mod.H3_LORA_FILE]:
        (folder / name).write_bytes(b"")
    return folder / mod.H3_LORA_FILE


def test_the_turbo_adapter_name_equals_the_vetting_profile_and_the_lock_has_peft() -> None:
    assert mod.H3_LORA_FILE == vetting.H3_LORA_FILE
    assert vetting.COMPANION_PROFILES["lora"].weights == (mod.H3_LORA_FILE,)
    lock = (HERE.parent / "requirements.lock").read_text()
    block = lock.split("\npeft==", 1)[1].split("\n", 3)
    assert block[0].strip().endswith("\\") and "--hash=sha256:" in block[1]
    assert "import peft" in (HERE.parent / "install-diffusers.sh").read_text()


def test_a_lora_directory_selects_the_turbo_family_and_its_fixed_8_step_schedule(
    tmp_path, s3
) -> None:
    pipeline = "MiniMaxH3ModularPipeline"
    assert mod.video_family_of(pipeline, tmp_path).name == "minimax-h3"
    _stage_lora(tmp_path)
    family = mod.video_family_of(pipeline, tmp_path)
    assert family.name == "minimax-h3-turbo" and family.steps == 8 and family.fixed_schedule
    engine = _h3_engine()
    engine.video_family = family
    mod.handle_invocation(_body(), engine)
    assert engine.text_pipe.calls[0]["num_inference_steps"] == 9  # 8 evaluations, 9 sigma points
    with pytest.raises(mod.ContractError, match="fixed distilled schedule"):
        mod.handle_invocation(_body(options__steps=20), engine)


def test_the_lora_directory_holds_only_the_named_adapter(tmp_path) -> None:
    assert mod.check_h3_lora_dir(tmp_path) is None
    _stage_lora(tmp_path, [mod.H3_LORA_FILE, "other.safetensors"])
    with pytest.raises(mod.ModelRefused, match="must hold only"):
        mod.check_h3_lora_dir(tmp_path)


def test_the_adapter_alpha_scalars_are_dropped_only_when_they_equal_the_rank(
    monkeypatch, tmp_path
) -> None:
    path = _stage_lora(tmp_path)
    _fake_safetensors(monkeypatch, _adapter())
    state = mod.h3_lora_state(path)
    assert state and not [k for k in state if k.endswith(".alpha")]
    assert all("lora" in k for k in state)
    _fake_safetensors(monkeypatch, _adapter(alpha_hi=64.0))  # rank 128 trained at alpha 64
    with pytest.raises(mod.ModelRefused, match="not the rank"):
        mod.h3_lora_state(path)


def test_h3_turbo_loads_the_adapter_before_the_pipeline_and_sets_the_video_shift(
    monkeypatch, tmp_path
) -> None:
    log: list = []
    diffusers = _fake_h3_libs(monkeypatch, log)
    _stage_lora(tmp_path)
    _fake_safetensors(monkeypatch, _adapter())

    class Mixin:
        transformer_name = "transformer"

        @staticmethod
        def lora_state_dict(sd, return_lora_metadata=False):
            return {f"transformer.{k}": v for k, v in sd.items()}, None

        @staticmethod
        def load_lora_into_transformer(state, transformer, adapter_name, metadata):
            log.append(("lora", adapter_name, len(state), type(transformer).__name__))

    diffusers.loaders = types.SimpleNamespace(MiniMaxH3LoraLoaderMixin=Mixin)
    shifts: list[float] = []
    sched = diffusers.MiniMaxH3Scheduler
    sched.set_shift = lambda self, s: shifts.append(s)
    monkeypatch.setattr(mod, "weight_bytes_of", lambda d: 146 * GB)
    monkeypatch.setattr(mod, "host_memory_bytes", lambda: 1152 * GB)
    sizes = {"transformer": 66 * GB, "text_encoder": 67 * GB}
    monkeypatch.setattr(
        pathlib.Path,
        "stat",
        lambda self, **k: types.SimpleNamespace(st_size=sizes.get(self.parent.name, 0)),
    )
    real_glob = pathlib.Path.glob
    monkeypatch.setattr(
        pathlib.Path,
        "glob",
        lambda self, pat: [self / "m.safetensors"] if self.name != mod.H3_LORA_DIR else real_glob(self, pat),
    )
    monkeypatch.setattr(mod, "DEVICE", "cuda")
    mod.load_h3(tmp_path, "bf16", None, diffusers, 80 * GB, 8)
    kinds = [e[0] for e in log]
    assert ("lora", "turbo", 4, "C") in log  # alphas dropped: 4 tensors
    assert kinds.index("lora") < kinds.index("workflow")
    assert shifts == [mod.H3_TURBO_VIDEO_SHIFT] == [6.0]
