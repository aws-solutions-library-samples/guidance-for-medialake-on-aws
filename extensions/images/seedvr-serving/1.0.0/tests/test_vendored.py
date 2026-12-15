"""The vendored SeedVR2 code is what the pin says it is, and does nothing it should not.

Runs without PyTorch. What these exist to catch:

* a vendored file edited after the offline vendoring step (``UPSTREAM.json`` hashes);
* a vendored module that reads a file, opens a socket, starts a process, unpickles or imports by
  name, anywhere in the code the image runs;
* ``seedvr_config.py`` drifting from the upstream YAML files it transcribes.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
IMAGE = HERE.parent
REPO = HERE.parents[4]
SRC = IMAGE / "src"
VENDORED = SRC / "seedvr2"


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


vendor = _load("vendor_seedvr2", REPO / "scripts" / "model_runtime" / "vendor_seedvr2.py")
config = _load("seedvr_config_under_test", SRC / "seedvr_config.py")

#: Imports and calls that would let vendored code reach outside the process or run other code.
FORBIDDEN_MODULES = {
    "subprocess", "socket", "urllib", "http", "requests", "httpx", "pickle", "cPickle",
    "shelve", "marshal", "importlib", "ctypes", "shutil", "tempfile", "huggingface_hub",
    "boto3", "botocore", "multiprocessing",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "open", "__import__", "system", "popen", "load"}


def _python_files():
    return sorted(VENDORED.rglob("*.py"))


def test_the_committed_tree_matches_upstream_json():
    assert vendor.check() == []


def test_the_pin_names_the_commit_and_licence():
    recorded = json.loads((IMAGE / "UPSTREAM.json").read_text())
    assert recorded["commit"] == "f7362118d67db1045f4374428a0f5c814c7d0b7a"
    assert recorded["license"] == "Apache-2.0"
    assert "Apache License" in (IMAGE / "LICENSE-seedvr2").read_text()[:200]
    replaced = [f["path"] for f in recorded["files"] if not f["verbatim"]]
    assert sorted(replaced) == sorted(vendor.REPLACED)
    # every verbatim file carries the hash of its upstream original, and the two agree
    for f in recorded["files"]:
        if f["verbatim"]:
            assert f["sha256"] == f["upstreamSha256"], f["path"]


def test_vendored_code_never_reaches_outside_the_process():
    problems = []
    for path in _python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(VENDORED).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [(node.module or "").split(".")[0]]
            else:
                names = []
            problems += [f"{rel}: imports {n}" for n in names if n in FORBIDDEN_MODULES]
            if isinstance(node, ast.Call):
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if called in FORBIDDEN_CALLS:
                    problems.append(f"{rel}:{node.lineno}: calls {called}()")
    assert problems == []


def test_the_7b_dit_settings_equal_the_upstream_yaml():
    main = yaml.safe_load((VENDORED / "_upstream" / "configs_7b" / "main.yaml").read_text())
    dit = main["dit"]["model"]
    interpolated = {"emb_dim", "block_type", "window", "window_method", "txt_dim"}
    for key, value in dit.items():
        if key == "__object__" or key in interpolated:
            continue
        # YAML 1.1 reads ``1e-5`` as a string; OmegaConf, which upstream uses, reads a float
        value = float(value) if key == "norm_eps" else value
        assert config.DIT_ARGS_7B[key] == value, key
    args = config.DIT_ARGS_7B
    assert args["emb_dim"] == 6 * dit["vid_dim"] and args["txt_dim"] == dit["vid_dim"]
    assert dit["block_type"] == "${eval:'${.num_layers} * [\"mmdit_sr\"]'}"
    assert args["block_type"] == dit["num_layers"] * ["mmdit_sr"]
    assert dit["window"] == "${eval:'${.num_layers} * [(4,3,3)]'}"
    assert args["window"] == dit["num_layers"] * [(4, 3, 3)]
    assert dit["window_method"].startswith("${eval:'${.num_layers} // 2 *")
    assert args["window_method"] == dit["num_layers"] // 2 * [
        "720pwin_by_size_bysize", "720pswin_by_size_bysize"
    ]
    # the sampler and the VAE are the same files' values
    vae = main["vae"]
    assert config.RUNNER_CONFIG["vae"]["scaling_factor"] == vae["scaling_factor"]
    assert config.RUNNER_CONFIG["vae"]["slicing"] == vae["slicing"]
    assert config.RUNNER_CONFIG["vae"]["memory_limit"] == vae["memory_limit"]
    assert main["diffusion"]["schedule"] == config.RUNNER_CONFIG["diffusion"]["schedule"]
    assert main["diffusion"]["sampler"] == config.RUNNER_CONFIG["diffusion"]["sampler"]


def test_the_dit_and_vae_settings_equal_the_upstream_yaml():
    main = yaml.safe_load((VENDORED / "_upstream" / "configs_3b" / "main.yaml").read_text())
    vae_yaml = yaml.safe_load(
        (VENDORED / "_upstream" / "src/models/video_vae_v3/s8_c16_t4_inflation_sd3.yaml").read_text()
    )
    dit = main["dit"]["model"]
    interpolated = {"emb_dim", "block_type", "window", "window_method", "txt_dim"}
    for key, value in dit.items():
        if key == "__object__" or key in interpolated:
            continue
        assert config.DIT_ARGS_3B[key] == value, key
    # the eval expressions, evaluated by hand
    assert dit["emb_dim"] == "${eval:'6 * ${.vid_dim}'}"
    assert config.DIT_ARGS_3B["emb_dim"] == 6 * dit["vid_dim"]
    assert dit["block_type"] == "${eval:'${.num_layers} * [\"mmdit_sr\"]'}"
    assert config.DIT_ARGS_3B["block_type"] == dit["num_layers"] * ["mmdit_sr"]
    assert dit["window"] == "${eval:'${.num_layers} * [(4,3,3)]'}"
    assert config.DIT_ARGS_3B["window"] == dit["num_layers"] * [(4, 3, 3)]
    assert config.DIT_ARGS_3B["txt_dim"] == dit["vid_dim"]
    assert len(config.DIT_ARGS_3B["window_method"]) == dit["num_layers"]
    for key, value in vae_yaml.items():
        assert config.VAE_ARGS[key] == value, key
    assert config.VAE_ARGS["freeze_encoder"] == main["vae"]["model"]["freeze_encoder"]
    vae = main["vae"]
    assert config.RUNNER_CONFIG["vae"]["scaling_factor"] == vae["scaling_factor"]
    assert config.RUNNER_CONFIG["vae"]["slicing"] == vae["slicing"]
    assert config.RUNNER_CONFIG["vae"]["memory_limit"] == vae["memory_limit"]
    diffusion = main["diffusion"]
    for part in ("schedule", "sampler"):
        assert config.RUNNER_CONFIG["diffusion"][part] == diffusion[part]
    sampling = {**diffusion["timesteps"]["sampling"], "steps": 1}
    assert config.RUNNER_CONFIG["diffusion"]["timesteps"]["sampling"] == sampling
    assert config.RUNNER_CONFIG["diffusion"]["timesteps"]["transform"] == diffusion["timesteps"]["transform"]


def test_the_replaced_modules_export_what_the_vendored_code_imports():
    wanted: dict[str, set[str]] = {"memory_manager": set(), "compatibility": set()}
    for path in _python_files():
        if path.relative_to(VENDORED).as_posix() in vendor.REPLACED:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level > 0 and node.module:
                leaf = node.module.rsplit(".", 1)[-1]
                if node.module.startswith("optimization.") and leaf in wanted:
                    wanted[leaf] |= {a.name for a in node.names}
    assert wanted["memory_manager"] and wanted["compatibility"]
    for name, symbols in wanted.items():
        defined: set[str] = set()
        for node in ast.parse((VENDORED / "optimization" / f"{name}.py").read_text()).body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                defined.add(node.name)
            elif isinstance(node, ast.Assign):
                defined |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        assert symbols <= defined, (name, symbols - defined)
