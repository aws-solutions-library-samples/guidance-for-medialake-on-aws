"""Tests for the hf-diffusers-serving server.

What these exist to catch, without a GPU:

* The allowlist drifting from the vetting profile. Vetting accepts a repository because its
  classes are on ``hub_vetting.DIFFUSERS_ASYNC``; if the image's list were wider, a model
  could pass through a route that vetting never saw, and if it were narrower an accepted
  model would fail at endpoint start.
* A staged model that names an unlisted class, carries Python files, or has no
  ``model_index.json`` starting the server.
* A malformed request reaching S3 or the GPU: every field is validated first.
* The ``result.json`` shape the worker's contract adapter reads.

Not covered, and only observable on a GPU endpoint (task 0.7 and the phase gate): that the
pinned diffusers loads FLUX.1-schnell, and the images it makes.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import sys
from typing import Any

import pytest
from PIL import Image

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[4]


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mod = _load("hf_diffusers_serve", HERE.parent / "src" / "serve.py")
vetting = _load("hub_vetting_for_image", REPO / "scripts" / "model_runtime" / "hub_vetting.py")

SNAPSHOT = next(
    (REPO / "extensions/models/hub-snapshots/black-forest-labs").glob("FLUX.1-schnell@*.json")
)


def _flux_model_index() -> str:
    return json.loads(SNAPSHOT.read_text())["files"]["model_index.json"]["content"]


# ─── Allowlist ─────────────────────────────────────────────────────────────


def test_the_allowlists_equal_the_vetting_profile() -> None:
    assert mod.ALLOWED_PIPELINES == vetting.DIFFUSERS_ASYNC.diffusers_pipelines
    assert mod.ALLOWED_COMPONENTS == vetting.DIFFUSERS_ASYNC.diffusers_components
    assert mod.PIPELINE_SETTINGS == vetting.DIFFUSERS_PIPELINE_SETTINGS


def test_a_boolean_pipeline_setting_is_not_a_component(tmp_path) -> None:
    index = json.loads(_flux_model_index()) | {"force_zeros_for_empty_prompt": True}
    _, components = mod.check_model_dir(_model_dir(tmp_path, index))
    assert "force_zeros_for_empty_prompt" not in components
    bad = json.loads(_flux_model_index()) | {"force_zeros_for_empty_prompt": ["my_pkg", "Hook"]}
    with pytest.raises(mod.ModelRefused, match="not a boolean"):
        mod.check_model_dir(_model_dir(tmp_path, bad))


def test_every_allowed_pipeline_has_defaults_and_an_image_to_image_class() -> None:
    assert set(mod.DEFAULTS) == set(mod.ALLOWED_PIPELINES)
    assert set(mod.IMG2IMG) == set(mod.ALLOWED_PIPELINES)
    assert mod.TEXT_TO_IMAGE <= mod.ALLOWED_PIPELINES


def _model_dir(tmp_path: pathlib.Path, index: str | dict) -> pathlib.Path:
    text = index if isinstance(index, str) else json.dumps(index)
    (tmp_path / "model_index.json").write_text(text)
    return tmp_path


def test_the_recorded_flux_schnell_index_passes(tmp_path) -> None:
    pipeline, components = mod.check_model_dir(_model_dir(tmp_path, _flux_model_index()))
    assert pipeline == "FluxPipeline"
    assert components["transformer"] == ("diffusers", "FluxTransformer2DModel")
    assert len(components) == 7


def test_an_unlisted_pipeline_is_refused(tmp_path) -> None:
    index = json.loads(_flux_model_index()) | {"_class_name": "MyCustomPipeline"}
    with pytest.raises(mod.ModelRefused, match="MyCustomPipeline"):
        mod.check_model_dir(_model_dir(tmp_path, index))


def test_an_unlisted_component_is_refused(tmp_path) -> None:
    index = json.loads(_flux_model_index()) | {"transformer": ["my_pkg", "Transformer"]}
    with pytest.raises(mod.ModelRefused, match="my_pkg.Transformer"):
        mod.check_model_dir(_model_dir(tmp_path, index))


def test_a_listed_class_under_another_library_is_refused(tmp_path) -> None:
    index = json.loads(_flux_model_index()) | {"vae": ["transformers", "AutoencoderKL"]}
    with pytest.raises(mod.ModelRefused, match="vae"):
        mod.check_model_dir(_model_dir(tmp_path, index))


def test_an_absent_optional_component_is_skipped(tmp_path) -> None:
    index = json.loads(_flux_model_index()) | {"image_encoder": [None, None]}
    _, components = mod.check_model_dir(_model_dir(tmp_path, index))
    assert "image_encoder" not in components


def test_python_files_in_the_model_are_refused(tmp_path) -> None:
    model = _model_dir(tmp_path, _flux_model_index())
    (model / "transformer").mkdir()
    (model / "transformer" / "modeling.py").write_text("print('hi')\n")
    with pytest.raises(mod.ModelRefused, match="Python files"):
        mod.check_model_dir(model)


@pytest.mark.parametrize("text", ["", "not json", "[]"])
def test_a_missing_or_broken_index_is_refused(tmp_path, text) -> None:
    model = tmp_path if not text else _model_dir(tmp_path, text)
    with pytest.raises(mod.ModelRefused):
        mod.check_model_dir(model)


def test_the_hub_is_offline_before_any_hub_library_loads() -> None:
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["TRANSFORMERS_OFFLINE"] == "1"
    source = (HERE.parent / "src" / "serve.py").read_text()
    assert "trust_remote_code" not in source.replace("``trust_remote_code`` is never", "")
    assert "custom_pipeline=" not in source and "DiffusionPipeline" not in source.split('"""', 2)[2]


# ─── Requests ──────────────────────────────────────────────────────────────


class FakeS3:
    def __init__(self, objects: dict[str, bytes] | None = None):
        self.objects = dict(objects or {})
        self.puts: list[tuple[str, str, str]] = []
        self.calls = 0

    def head_object(self, Bucket: str, Key: str) -> dict:
        self.calls += 1
        return {"ContentLength": len(self.objects[f"{Bucket}/{Key}"])}

    def get_object(self, Bucket: str, Key: str) -> dict:
        self.calls += 1
        return {"Body": io.BytesIO(self.objects[f"{Bucket}/{Key}"])}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.calls += 1
        self.objects[f"{Bucket}/{Key}"] = Body
        self.puts.append((Bucket, Key, ContentType))


class FakeTorch:
    class Generator:
        def __init__(self, device: str):
            self.device = device

        def manual_seed(self, seed: int):
            self.seed = seed
            return self


class FakePipe:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any):
        self.calls.append(kwargs)
        image = Image.new("RGB", (kwargs["width"], kwargs["height"]), (10, 20, 30))
        return type("Out", (), {"images": [image] * kwargs["num_images_per_prompt"]})()


@pytest.fixture
def s3(monkeypatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(mod, "s3", fake)
    return fake


def _engine(pipeline: str = "FluxPipeline") -> Any:
    text = FakePipe() if pipeline in mod.TEXT_TO_IMAGE else None
    return mod.Engine(pipeline, text, FakePipe(), FakeTorch)


def _body(**over: Any) -> bytes:
    req: dict[str, Any] = {
        "schema": mod.REQUEST_SCHEMA,
        "jobId": "job-1",
        "input": {"prompt": "a lighthouse at dusk"},
        "options": {"width": 512, "height": 512, "seed": 7},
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


_DROP = object()


def test_text_to_image_writes_pngs_and_result_json(s3) -> None:
    engine = _engine()
    ack = mod.handle_invocation(_body(options__numImages=2), engine)
    assert ack == {
        "schema": "image.model-ack.v1",
        "resultUri": "s3://out-bucket/async-output/results/job-1/result.json",
        "summary": {"images": 2, "computeSeconds": ack["summary"]["computeSeconds"]},
    }
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    assert result["schema"] == "image.diffusers-result.v1"
    assert result["task"] == "text-to-image" and result["seed"] == 7 and result["steps"] == 4
    assert [i["uri"] for i in result["images"]] == [
        "s3://out-bucket/async-output/results/job-1/images/0.png",
        "s3://out-bucket/async-output/results/job-1/images/1.png",
    ]
    first = result["images"][0]
    assert (first["width"], first["height"], first["contentType"]) == (512, 512, "image/png")
    assert len(first["sha256"]) == 64
    call = engine.text_pipe.calls[0]
    assert call["guidance_scale"] == 0.0 and call["max_sequence_length"] == 256
    assert call["generator"].seed == 7 and "negative_prompt" not in call


def test_image_to_image_reads_the_source_and_uses_the_twin_pipeline(s3) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (255, 0, 0)).save(buf, format="PNG")
    s3.objects["in-bucket/src.png"] = buf.getvalue()
    engine = _engine()
    mod.handle_invocation(
        _body(input__imageUri="s3://in-bucket/src.png", input__strength=0.4), engine
    )
    assert engine.text_pipe.calls == []
    call = engine.img2img_pipe.calls[0]
    assert call["strength"] == 0.4 and call["image"].size == (512, 512)
    result = json.loads(s3.objects["out-bucket/async-output/results/job-1/result.json"])
    assert result["task"] == "image-to-image" and result["strength"] == 0.4


def test_an_image_to_image_only_pipeline_needs_an_image(s3) -> None:
    with pytest.raises(mod.ContractError, match="image-to-image only"):
        mod.handle_invocation(_body(), _engine("FluxImg2ImgPipeline"))


def test_negative_prompts_reach_pipelines_that_take_them(s3) -> None:
    engine = _engine("StableDiffusionXLPipeline")
    mod.handle_invocation(_body(input__negativePrompt="blurry"), engine)
    call = engine.text_pipe.calls[0]
    assert call["negative_prompt"] == "blurry" and call["num_inference_steps"] == 30
    assert "max_sequence_length" not in call


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"schema": "audio.model-request.v1"}, "schema"),
        ({"input__prompt": ""}, "prompt"),
        ({"input__prompt": "x" * 4001}, "prompt"),
        ({"input__imageUri": "https://example.com/a.png"}, "s3://"),
        ({"input__strength": 0}, "strength"),
        ({"options__width": 500}, "multiple of 16"),
        ({"options__height": 4096}, "height"),
        ({"options__steps": 0}, "steps"),
        ({"options__steps": True}, "steps"),
        ({"options__numImages": 5}, "numImages"),
        ({"options__seed": -1}, "seed"),
        ({"options__guidanceScale": "7"}, "guidanceScale"),
        ({"output__resultPrefix": _DROP}, "s3://"),
    ],
)
def test_malformed_requests_are_refused_before_any_s3_call(s3, over, message) -> None:
    body = _body(**over)
    with pytest.raises(mod.ContractError, match=message):
        mod.handle_invocation(body, _engine())
    assert s3.calls == 0


def test_a_non_json_body_is_a_contract_error(s3) -> None:
    with pytest.raises(mod.ContractError, match="not JSON"):
        mod.handle_invocation(b"{", _engine())


def test_an_oversized_or_unreadable_source_image_is_refused(s3, monkeypatch) -> None:
    s3.objects["in-bucket/a.png"] = b"not an image"
    with pytest.raises(mod.ContractError, match="readable image"):
        mod.handle_invocation(_body(input__imageUri="s3://in-bucket/a.png"), _engine())
    monkeypatch.setattr(mod, "MAX_INPUT_BYTES", 4)
    with pytest.raises(mod.ContractError, match="exceeds"):
        mod.handle_invocation(_body(input__imageUri="s3://in-bucket/a.png"), _engine())
    assert s3.puts == []


def test_a_short_pipeline_result_is_an_error(s3) -> None:
    engine = _engine()
    engine.text_pipe = lambda **kw: type("Out", (), {"images": []})()
    with pytest.raises(RuntimeError, match="returned 0 images"):
        mod.handle_invocation(_body(), engine)
    assert s3.puts == []


def test_arguments_a_pipeline_does_not_take_are_dropped(s3) -> None:
    seen: dict[str, Any] = {}

    class Sdxl:  # StableDiffusionXLImg2ImgPipeline.__call__ has no width or height
        def __call__(
            self,
            prompt,
            image,
            strength,
            num_inference_steps,
            guidance_scale,
            num_images_per_prompt,
            generator,
            negative_prompt=None,
        ):
            seen.update(locals())
            return type("Out", (), {"images": [image] * num_images_per_prompt})()

    buf = io.BytesIO()
    Image.new("RGB", (64, 64)).save(buf, format="PNG")
    s3.objects["in-bucket/src.png"] = buf.getvalue()
    engine = mod.Engine("StableDiffusionXLPipeline", FakePipe(), Sdxl(), FakeTorch)
    mod.handle_invocation(_body(input__imageUri="s3://in-bucket/src.png"), engine)
    assert seen["image"].size == (512, 512) and "width" not in seen



# ─── Memory plan (1.1.0) ───────────────────────────────────────────────────

GB = 10**9


@pytest.mark.parametrize(
    ("weights", "gpu", "host", "mode"),
    [
        (10 * GB, 24 * GB, 32 * GB, "gpu"),  # SDXL-sized on an L4
        (34 * GB, 48 * GB, 64 * GB, "gpu"),  # FLUX on an L40S
        (34 * GB, 24 * GB, 128 * GB, "offload"),  # FLUX on an A10G, ml.g5.8xlarge
        (34 * GB, 80 * GB, 2048 * GB, "gpu"),  # FLUX on an H100
    ],
)
def test_the_memory_plan(weights, gpu, host, mode) -> None:
    assert mod.plan_memory(weights, gpu, host) == mode


def test_flux_does_not_offload_on_64_gb_of_host_memory() -> None:
    """Measured: 34 GB of weights stalled a 64 GB ml.g5.4xlarge; refuse rather than hang."""
    with pytest.raises(mod.ModelTooLarge):
        mod.plan_memory(34 * GB, 24 * GB, 64 * GB)


def test_the_headroom_rule_equals_vetting() -> None:
    prof = vetting.DIFFUSERS_ASYNC
    assert (mod.HEADROOM_RATIO, mod.HEADROOM_MIN_BYTES) == (
        prof.headroom_ratio,
        prof.headroom_min_bytes,
    )
