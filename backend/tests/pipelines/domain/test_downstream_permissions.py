"""domain.downstream_permissions — which batch downstreams act as the creator, with what."""

from __future__ import annotations

from types import SimpleNamespace as NS

from domain.downstream_permissions import (
    downstream_pipelines_for,
    missing_actor_permissions,
    produced_purposes_of,
    required_actor_permissions,
)


def _pipeline(pipeline_id, *, status="deployed", trigger=None, nodes=(), configured=()):
    all_nodes = []
    if trigger is not None:
        all_nodes.append(NS(node_type="batch-settled-trigger", configuration=trigger))
    all_nodes += [NS(node_type=n, configuration={}) for n in nodes]
    all_nodes += [NS(node_type=n, configuration=c) for n, c in configured]
    return NS(
        pipeline_id=pipeline_id,
        name=pipeline_id,
        status=NS(value=status),
        configuration=NS(nodes=all_nodes),
    )


def test_required_permissions_come_from_actor_nodes_only():
    p = _pipeline("dl", trigger={}, nodes=["request-download", "send-email", "register-renditions"])
    assert required_actor_permissions(p) == {"assets:download"}
    assert required_actor_permissions(_pipeline("x", trigger={}, nodes=["send-email"])) == set()


def test_downstream_matching_by_source_and_kind_and_status():
    for_us = _pipeline("a", trigger={"source_pipelines": ["src"]})
    for_any = _pipeline("b", trigger={"source_pipelines": []})
    for_other = _pipeline("c", trigger={"source_pipelines": ["other"]})
    uploads_only = _pipeline("d", trigger={"batch_kinds": ["upload_batch"]})
    draft = _pipeline("e", status="draft", trigger={})
    no_trigger = _pipeline("f")
    found = downstream_pipelines_for(
        "src", [for_us, for_any, for_other, uploads_only, draft, no_trigger]
    )
    assert [p.pipeline_id for p in found] == ["a", "b"]


def test_missing_uses_the_platform_matcher():
    dl = _pipeline("Batch Download", trigger={}, nodes=["request-download"])
    assert missing_actor_permissions(["assets:read"], [dl]) == [
        ("Batch Download", "assets:download")
    ]
    assert missing_actor_permissions(["assets:download"], [dl]) == []
    assert missing_actor_permissions(["assets:*"], [dl]) == []
    assert missing_actor_permissions(["*:*"], [dl]) == []
    assert missing_actor_permissions([], []) == []


def test_produced_purposes_are_read_off_the_registering_nodes():
    assert produced_purposes_of(_pipeline("a", nodes=["register-renditions"])) == {"proxy/reframe"}
    assert produced_purposes_of(
        _pipeline("b", configured=[("register-renditions", {"purpose": "proxy/web"})])
    ) == {"proxy/web"}
    assert produced_purposes_of(
        _pipeline(
            "c",
            configured=[
                ("representation-register", {"outputPurposes": ["proxy/viewing"]}),
                ("mediaconvert-submit", {"register_outputs": False}),
            ],
        )
    ) == {"proxy/viewing"}
    assert produced_purposes_of(_pipeline("d", configured=[("mediaconvert-submit", {})])) == {
        "proxy/viewing",
        "stem/audio",
        "still/filmstrip",
    }
    assert produced_purposes_of(_pipeline("e", nodes=["face-detect"])) == set()
    assert produced_purposes_of(
        _pipeline("f", configured=[("register-renditions", {"purpose": "{{nodes.t.output.p}}"})])
    ) == {"*"}


def test_a_wildcard_downstream_selecting_on_purposes_applies_only_to_producers():
    """Batch Download reacts to every pipeline's batches that produced proxy/reframe. A face
    pipeline never produces one, so starting it from the Bin needs no download scope."""
    download = _pipeline(
        "dl",
        trigger={"source_pipelines": [], "produced_purposes": ["proxy/reframe"]},
        nodes=["request-download"],
    )
    reframe = _pipeline("social", nodes=["register-renditions"])
    faces = _pipeline("faces", nodes=["face-detect", "update-asset-metadata"])
    unknown = _pipeline(
        "any", configured=[("register-renditions", {"purpose": "{{nodes.t.output.purpose}}"})]
    )
    assert downstream_pipelines_for("social", [download], source_pipeline=reframe) == [download]
    assert downstream_pipelines_for("faces", [download], source_pipeline=faces) == []
    assert downstream_pipelines_for("any", [download], source_pipeline=unknown) == [download]
    # Without the source pipeline to inspect, the selector cannot exclude: it applies.
    assert downstream_pipelines_for("faces", [download]) == [download]
    # Naming the source does not widen it: the rule needs BOTH the source and a produced
    # purpose to match, and a pipeline that cannot produce one never starts the downstream.
    named = _pipeline(
        "dl2",
        trigger={"source_pipelines": ["faces"], "produced_purposes": ["proxy/reframe"]},
        nodes=["request-download"],
    )
    assert downstream_pipelines_for("faces", [named], source_pipeline=faces) == []
