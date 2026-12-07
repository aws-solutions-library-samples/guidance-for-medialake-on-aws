"""The seal's final resolve body and redaction."""

from __future__ import annotations

import seal

CROPS = [{"key": f"tenants/t/faces/live/h/T1/{i}.jpg", "quality": {"heightPx": 200, "yaw": 0, "sharpness": 80}}
         for i in range(3)]  # fmt: skip


def test_the_final_resolve_takes_qualifying_faces_and_lists_the_rest():
    faces = {
        "F1": {"frames": [[0, 20_000]], "screen_ms": 22_000, "best_crops": CROPS},
        "F2": {"frames": [[0, 2000]], "screen_ms": 2000, "best_crops": CROPS[:1]},
    }
    body = seal.final_resolve_body(faces, {"0": {"F1": 0.1, "F2": 0.02}}, hour_id="h", source_asset_id="s",
                                   assignment_id="a" * 16, interval_ms=2000, card_pairs=[])  # fmt: skip
    assert [f.get("resolve", False) for f in body["faces"]] == [True, False]
    assert body["cooccurring"] == [["F1", "F2"]]
    assert seal.final_resolve_body({"F2": faces["F2"]}, {}, hour_id="h", source_asset_id="s",
                                   assignment_id="a" * 16, interval_ms=2000, card_pairs=[]) is None  # fmt: skip


def test_redaction_keeps_conclusions_only():
    doc = {"assignment_id": "a" * 16, "faces": {"F1": {}}, "frame_faces": {"0": {}}, "card_readings": [1],
           "turns": {"H1": [[0, 1]]}, "face_people": {"F1": {}}, "speaker_faces": {}, "card_pairs": [],
           "collection_id": "c", "tracks": {"T1": "F1"}}  # fmt: skip
    out = seal.redacted(doc)
    assert out["sealed"] is True
    assert set(out) == {
        "assignment_id",
        "turns",
        "face_people",
        "speaker_faces",
        "card_pairs",
        "sealed",
    }


def test_the_final_resolve_is_split_into_batches_of_resolving_faces():
    # 1.0.3: thirty faces in one request ran past the entities API's 35 s limit.
    faces = {
        f"F{i}": {"frames": [[0, 20_000]], "screen_ms": 22_000, "best_crops": CROPS}
        for i in range(12)
    }
    faces["G"] = {"frames": [[0, 2000]], "screen_ms": 2000, "best_crops": CROPS[:1]}
    body = seal.final_resolve_body(faces, {"0": dict.fromkeys(faces, 0.1)}, hour_id="h", source_asset_id="s",
                                   assignment_id="a" * 16, interval_ms=2000, card_pairs=[])  # fmt: skip
    batches = seal.final_resolve_batches(body)
    assert [sum(1 for f in b["faces"] if f.get("resolve")) for b in batches] == [5, 5, 2]
    assert [f["faceId"] for f in batches[0]["faces"] if not f.get("resolve")] == ["G"]
    assert all(
        not f.get("resolve") or b is batches[0] or f["faceId"] != "G"
        for b in batches
        for f in b["faces"]
    )
    for b in batches:
        ids = {f["faceId"] for f in b["faces"]}
        assert b["cooccurring"] and all(a in ids and c in ids for a, c in b["cooccurring"])
        assert b["assignmentId"] == "a" * 16 and b["scopeAssetId"] == "h"
    resolved = [f["faceId"] for b in batches for f in b["faces"] if f.get("resolve")]
    assert sorted(resolved) == sorted(f"F{i}" for i in range(12))
    assert seal.final_resolve_batches(None) == []
