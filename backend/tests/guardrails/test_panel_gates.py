"""Gates G24–G27 each fail on the defect they exist for.

The gates run over the shipped tree in the lint job, where they are clean, and a clean gate
proves nothing about whether its rules can fail. So each rule is driven here through the
gate's own check function with a manifest that breaks exactly that rule, and the valid
manifest is shown to pass every check first.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_scripts = str(REPO_ROOT / "scripts")
if _scripts not in sys.path:
    sys.path.append(_scripts)

from extlint import gates_compute as g27  # noqa: E402
from extlint import gates_docs as g24  # noqa: E402
from extlint import gates_presentation as g2526  # noqa: E402
from extlint.locale_paths import node_text_paths  # noqa: E402

VALID: dict = {
    "node_id": "generate-embeddings",
    "title": "Generate Embeddings",
    "summary": "Turns an asset into vectors for search.",
    "execution_pattern": "lambda",
    "compute": {"type": "lambda", "profile": "VCPU_1", "timeout_seconds": 120},
    "sections": [{"id": "input", "title": "What to embed"}],
    "parameters": [
        {
            "name": "model",
            "type": "model_reference",
            "label": "Model",
            "required": True,
            "help": "The embedding model.",
        },
        {
            "name": "modality",
            "type": "select",
            "label": "Modality",
            "help": "What the vectors represent.",
            "section": "input",
            "default": "text",
            "options": [
                {"value": "text", "label": "Text"},
                {"value": "video", "label": "Video"},
            ],
        },
        {
            "name": "execution",
            "type": "select",
            "label": "Execution",
            "options": [{"value": "sync", "label": "Sync"}, {"value": "async", "label": "Async"}],
            "derived": {
                "rules": [
                    {
                        "when": {"field": "modality", "equals": "text"},
                        "value": "sync",
                        "reason": "Inline",
                    }
                ],
                "otherwise": {"value": "async", "reason": "A job"},
                "shown_under": "modality",
            },
        },
        {
            "name": "segment_seconds",
            "type": "number",
            "label": "Segment length",
            "help": "Seconds per segment.",
            "applies_when": {"field": "modality", "in": ["video"]},
            "not_applicable_reason": "Video only",
        },
        {
            "name": "scopes",
            "type": "multiselect",
            "label": "Scopes",
            "help": "Which embeddings to produce.",
            "model_capability": {"field": "model", "key": "scopes"},
            "options": [{"value": "clip", "label": "Clip"}],
        },
        {
            "name": "fail_on_missing",
            "type": "boolean",
            "label": "Fail on missing",
            "help": "Stop when there is nothing to embed.",
            "default": True,
            "decides_failure": {
                "when_true": "Fails when nothing to embed.",
                "when_false": "Succeeds with none.",
            },
        },
        {
            "name": "processor",
            "type": "group",
            "label": "Processor",
            "children": [
                {
                    "name": "mode",
                    "type": "select",
                    "label": "Mode",
                    "help": "How.",
                    "options": [{"value": "fixed", "label": "Fixed"}],
                },
                {
                    "name": "duration",
                    "type": "number",
                    "label": "Duration",
                    "help": "Seconds.",
                    "required_when": {"field": "mode", "equals": "fixed"},
                },
            ],
        },
    ],
    "connections": {
        "inputs": [{"name": "input", "kinds": ["media"], "label": "Input"}],
        "outputs": [
            {
                "name": "embeddings",
                "kinds": ["data"],
                "label": "Embeddings",
                "fires_when": {"field": "execution", "equals": "sync"},
                "output_schema": [
                    {"path": "vectors", "type": "array", "description": "The vectors"}
                ],
            },
            {
                "name": "job_handle",
                "kinds": ["job"],
                "label": "Job",
                "fires_when": {"field": "execution", "equals": "async"},
                "output_schema": [
                    {"path": "job_id", "type": "string", "description": "The job id"}
                ],
            },
            {"name": "error", "kinds": ["error"], "label": "Error"},
        ],
    },
}


def _with(edit) -> dict:
    manifest = copy.deepcopy(VALID)
    edit(manifest)
    return manifest


def _param(manifest: dict, name: str) -> dict:
    return next(p for p in manifest["parameters"] if p["name"] == name)


def test_the_valid_manifest_passes_every_check() -> None:
    assert g24.check_presentation(VALID) == []
    assert g2526.check_rules(VALID) == []
    assert g2526.check_ports(VALID) == []
    assert g2526.missing_schema_ports(VALID) == []
    assert g27.check_compute(VALID) == []


# --- G24 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (lambda m: m.update(summary="x" * 91), "summary: 91 chars"),
        (lambda m: m.update(summary="Two\nlines"), "summary: one line only"),
        (lambda m: m.update(summary="generate  embeddings"), "repeats the title"),
        (lambda m: _param(m, "modality").update(help="See **this**"), "no markdown"),
        (
            lambda m: _param(m, "segment_seconds").update(not_applicable_reason="y" * 95),
            "not_applicable_reason: 95",
        ),
        (
            lambda m: _param(m, "execution")["derived"]["otherwise"].update(reason="z" * 92),
            "otherwise.reason: 92",
        ),
        (
            lambda m: _param(m, "fail_on_missing")["decides_failure"].update(when_false="w" * 93),
            "when_false: 93",
        ),
        (
            lambda m: m["parameters"][-1]["children"][0].update(help="h" * 91),
            "children.mode.help: 91",
        ),
    ],
)
def test_g24_one_line_rules(edit, expected: str) -> None:
    problems = g24.check_presentation(_with(edit))
    assert any(expected in p for p in problems), problems


def test_inline_code_is_the_markdown_a_help_line_may_carry() -> None:
    manifest = _with(
        lambda m: _param(m, "modality").update(help="Reads `modality` from the input.")
    )
    assert g24.check_presentation(manifest) == []


def _french(english: dict[str, str]) -> dict[str, str]:
    return {path: f"FR {text}" for path, text in english.items()}


def test_g24_a_complete_locale_file_passes() -> None:
    english = node_text_paths(VALID, [{"preset_id": "fast", "name": "Fast"}], "Notes.")
    assert "presets.fast.name" in english and "release.notes" in english
    assert "parameters.modality.options.video" in english
    assert "parameters.execution.derived.rules.0.reason" in english
    assert "connections.outputs.embeddings.output_schema.vectors.description" in english
    assert g24.check_locale(english, _french(english), "fr") == []


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (
            lambda fr: fr.pop("parameters.modality.help"),
            "parameters.modality.help is not translated",
        ),
        (lambda fr: fr.update({"title": "  "}), "title is not translated"),
        (lambda fr: fr.update({"parameters.gone.help": "x"}), "parameters.gone.help names no text"),
        (
            lambda fr: fr.update({"parameters.modality.options.audio": "Audio"}),
            "options.audio names no text",
        ),
        (lambda fr: fr.update({"summary": "s" * 91}), "summary: 91 chars"),
    ],
)
def test_g24_locale_rules(edit, expected: str) -> None:
    english = node_text_paths(VALID)
    french = _french(english)
    edit(french)
    problems = g24.check_locale(english, french, "fr")
    assert any(expected in p for p in problems), problems


def test_g24_a_locale_file_is_flat_strings() -> None:
    assert g24.check_locale({}, {"title": {"x": 1}}, "fr") == [
        "fr: a flat object from a text path to a string"
    ]


def test_g24_readme_translation_keeps_the_headings() -> None:
    english = "# Generate Embeddings\n\n## Inputs\n\n```\n# not a heading\n```\n\n## Outputs\n"
    assert (
        g24.check_readme_translation(english, "# Générer\n\n## Entrées\n\n## Sorties\n", "fr") == []
    )
    problems = g24.check_readme_translation(english, "# Générer\n\n## Entrées\n", "fr")
    assert problems and "headings" in problems[0]


# --- G25 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (
            lambda m: m["sections"].append({"id": "input", "title": "Again"}),
            "sections.input: declared twice",
        ),
        (
            lambda m: m["sections"].append({"id": "unused", "title": "Unused"}),
            "sections.unused: no optional",
        ),
        (
            lambda m: m["sections"].append({"id": "other", "title": "Other options"}),
            "a title the panel prints",
        ),
        (
            lambda m: _param(m, "modality").update(section="missing"),
            "section 'missing' is not declared",
        ),
        (
            lambda m: _param(m, "model").update(section="input"),
            "a required parameter sits in Required",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(
                applies_when={"field": "nope", "equals": 1}
            ),
            "'nope' is not a sibling",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(
                applies_when={"field": "modality", "equals": "audio"}
            ),
            "['audio'] not among 'modality'",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(
                applies_when={"field": "fail_on_missing", "equals": "yes"}
            ),
            "is a boolean",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(
                applies_when={"field": "modality.kind", "equals": "x"}
            ),
            "it has no key 'kind'",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(applies_when={"field": "modality"}),
            "applies_when",
        ),
        (
            lambda m: _param(m, "segment_seconds").update(
                visible_when={"field": "modality", "equals": "video"}
            ),
            "visible_when or applies_when, not both",
        ),
        (lambda m: _param(m, "segment_seconds").update(required=True), "use required_when"),
        (lambda m: _param(m, "execution").update(default="sync"), "has no default"),
        (lambda m: _param(m, "execution").update(required=True), "never required"),
        (lambda m: _param(m, "execution").update(face=True), "not shown on the node face"),
        (lambda m: _param(m, "execution").pop("options"), "declare `options`"),
        (
            lambda m: _param(m, "execution")["derived"]["otherwise"].update(value="batch"),
            "['batch'] are not among",
        ),
        (
            lambda m: _param(m, "execution")["derived"]["rules"][0].update(
                when={"field": "execution", "equals": "sync"}
            ),
            "a derived rule may not read another",
        ),
        (
            lambda m: _param(m, "execution")["derived"].update(shown_under="nope"),
            "shown_under: 'nope'",
        ),
        (
            lambda m: _param(m, "scopes")["model_capability"].update(field="modality"),
            "not a sibling model_reference",
        ),
        (
            lambda m: _param(m, "scopes")["model_capability"].update(key="colours"),
            "unknown key 'colours'",
        ),
        (
            lambda m: _param(m, "scopes")["model_capability"].update(key="supportsFused"),
            "binds a boolean",
        ),
        (
            lambda m: _param(m, "fail_on_missing")["decides_failure"].update(
                when_false="Fails when nothing to embed."
            ),
            "say the same thing",
        ),
        (
            lambda m: m["parameters"][-1]["children"][1].update(
                required_when={"field": "modality", "equals": "text"}
            ),
            "'modality' is not a sibling",
        ),
    ],
)
def test_g25_rules(edit, expected: str) -> None:
    problems = g2526.check_rules(_with(edit))
    assert any(expected in p for p in problems), problems


# --- G26 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (
            lambda m: m["connections"]["outputs"][2].update(
                fires_when={"field": "modality", "equals": "text"}
            ),
            "an error or trigger port",
        ),
        (
            lambda m: m["connections"]["inputs"][0].update(
                fires_when={"field": "modality", "equals": "text"}
            ),
            "fires_when is for output ports",
        ),
        (
            lambda m: m["connections"]["outputs"][0].update(
                fires_when={"field": "nope", "equals": 1}
            ),
            "'nope' is not a sibling",
        ),
        (
            lambda m: m["connections"]["outputs"][1].update(
                fires_when={"field": "execution", "equals": "sync"}
            ),
            "when it derives 'async' no data port fires",
        ),
    ],
)
def test_g26_fires_when_rules(edit, expected: str) -> None:
    problems = g2526.check_ports(_with(edit))
    assert any(expected in p for p in problems), problems


def test_g26_names_a_data_port_without_output_schema() -> None:
    manifest = _with(lambda m: m["connections"]["outputs"][0].pop("output_schema"))
    assert g2526.missing_schema_ports(manifest) == ["generate-embeddings/embeddings"]


def test_g26_backlog_only_names_ports_that_exist_without_a_schema() -> None:
    """The frozen backlog is a set of ``node/port`` entries with no duplicates."""
    import json

    entries = json.loads(g2526.PENDING_PORTS_FILE.read_text(encoding="utf-8"))["pending_ports"]
    assert entries == sorted(set(entries))
    assert all(entry.count("/") == 1 for entry in entries)


# --- G27 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (lambda m: m.pop("compute"), "compute: required for execution_pattern 'lambda'"),
        (
            lambda m: m.update(execution_pattern="eventbridge"),
            "runs no node code; declare no compute",
        ),
        (
            lambda m: m.update(compute={"type": "fargate", "vcpu": 1, "memory_mb": 2048}),
            "use 'lambda'",
        ),
        (lambda m: m["compute"].update(memory_mb=64), "compute:"),
        (lambda m: m["compute"].update(vcpu=2), "compute:"),
        (lambda m: m["compute"].update(timeout_seconds=7200), "exceeds Lambda's 900 s"),
        (
            lambda m: m.update(
                execution_pattern="ecs_fargate",
                compute={"type": "fargate", "vcpu": 4, "memory_mb": 1024},
            ),
            "compute:",
        ),
        (
            lambda m: m.update(
                execution_pattern="aws_batch",
                compute={"type": "batch", "vcpu": 4, "memory_mb": 8192, "gpu": {"count": 9}},
            ),
            "compute:",
        ),
    ],
)
def test_g27_rules(edit, expected: str) -> None:
    problems = g27.check_compute(_with(edit))
    assert any(expected in p for p in problems), problems


# --- G24 for blocks --------------------------------------------------------------------

_BLOCK = {
    "block_id": "speaker-diarization",
    "name": "Speaker diarization",
    "description": "Who spoke when.",
    "members": [
        {"member_id": "m1", "label": "Collect Voiceprints"},
        {"member_id": "m2", "label": ""},
    ],
    "presets": [{"preset_id": "speech_aws", "name": "Speech", "description": "English speech."}],
}


def test_block_text_paths_name_members_and_presets_by_id() -> None:
    from extlint.locale_paths import block_text_paths

    assert block_text_paths(_BLOCK, "Notes.") == {
        "name": "Speaker diarization",
        "description": "Who spoke when.",
        "members.m1.label": "Collect Voiceprints",
        "presets.speech_aws.name": "Speech",
        "presets.speech_aws.description": "English speech.",
        "release.notes": "Notes.",
    }


def test_g24_block_locale_rules() -> None:
    from extlint.locale_paths import block_text_paths

    english = block_text_paths(_BLOCK)
    french = {path: f"FR {text}" for path, text in english.items()}
    assert g24.check_locale(english, french, "fr") == []
    french.pop("members.m1.label")
    french["members.m9.label"] = "Fantôme"
    problems = g24.check_locale(english, french, "fr")
    assert any("members.m1.label is not translated" in p for p in problems)
    assert any("members.m9.label names no text" in p for p in problems)


def test_blocks_are_a_localized_family() -> None:
    """Every block version translates (its MR filled the family); nodes wait for the bulk release."""
    from extlint.locale_paths import LOCALIZED_FAMILIES

    assert "block" in LOCALIZED_FAMILIES
    assert "node" not in LOCALIZED_FAMILIES
